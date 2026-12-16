"""Versioned CEO-authorised SAFE and conditional certificate packs.

A signature is applied only to the two exact PDFs reviewed by the configured CEO.
Filing and investor delivery are retried by the communications job.
"""
import json
import os
import uuid
from datetime import datetime, timezone
from html import escape
from io import BytesIO
from urllib.parse import quote

from fastapi import HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app import runtime
from app.libs.database import db_connection
from app.libs.email_brand import button, render_email
from app.libs.email_queue import enqueue_email
from app.libs.investor_safe_documents import (
    SHA, TEMPLATE_KEY, _template, PRIVATE_HEADERS)
from app.libs.investor_document_templates import fill_word, word_to_pdf, fill_certificate, safe_values
from app.libs.investor_references import allocate_reference
from app.libs.url_helpers import get_frontend_path

CEO_EMAILS = ('tumilebonjo@gmail.com', 'tumi@citizenbank.co.ls')
SOURCE_FIELDS = ('full_name','email','phone','id_number','street_address','city',
                 'state_province','postal_code','country','total_amount','amount_paid','num_shares',
                 'price_per_share','instrument_type','document_reference')

async def hydrate(conn, sub, reference):
    data = dict(sub)
    profile = await conn.fetchrow('''SELECT p.* FROM user_profiles p
        WHERE p.user_id=$1 OR p.user_id IN (SELECT m.subject FROM platform.identity_mapping m
          WHERE m.person_id=$2 AND m.provider='stack_auth' AND m.status='verified')
        ORDER BY (p.user_id=$1) DESC NULLS LAST LIMIT 1''',data.get('user_id'),data.get('investor_person_id'))
    if profile:
        for key in ('street_address','city','state_province','postal_code','country','phone','id_number'):
            if not data.get(key):
                data[key] = profile[key]
    data['document_reference'] = reference
    return data

def source_hash(sub, template, terms=None):
    data = {key: str(sub.get(key)) if sub.get(key) is not None else None for key in SOURCE_FIELDS}
    data['template_sha256'] = template['source_sha256']
    data['template_version'] = template['version']
    data['terms'] = terms or {}
    return SHA(json.dumps(data, sort_keys=True, separators=(',', ':')).encode())

async def ceo_identity(conn):
    configured = os.environ.get('CITIZEN_CEO_SIGNER_SUBJECT', '').strip()
    rows = await conn.fetch('''SELECT DISTINCT p.user_id,p.email,p.full_name FROM user_profiles p
        JOIN platform.identity_mapping m ON m.subject=p.user_id AND m.provider='stack_auth' AND m.status='verified'
        JOIN platform.person person ON person.id=m.person_id
        WHERE p.status='active' AND p.email_verified=true AND person.status='active'
          AND lower(trim(p.email))=ANY($1::text[])''',list(CEO_EMAILS))
    if configured:
        rows = [r for r in rows if r['user_id']==configured]
    if len(rows)!=1:
        raise HTTPException(503, 'The CEO needs one verified account, or an administrator must configure the CEO signing identity.')
    return rows[0]

async def super_admin(conn, subject):
    return await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM user_roles u JOIN roles r ON r.id=u.role_id
        WHERE u.user_id=$1 AND r.role_name='super_admin')""", subject)

def signed_pdf(original, signature, name, signed_at, digest, kind):
    reader = PdfReader(BytesIO(original))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    page = BytesIO()
    c = canvas.Canvas(page, pagesize=A4)
    c.setFillColorRGB(.07,.13,.32)
    c.setFont('Helvetica-Bold', 16)
    c.drawString(48, 790, 'CEO signing authorization')
    c.setFont('Helvetica', 10)
    for y, line in [(754, 'Document: ' + kind), (733, 'Signer: ' + name[:90]),
                    (712, 'Authorized: ' + signed_at.strftime('%Y-%m-%d %H:%M:%S UTC')),
                    (691, 'Original SHA-256: ' + digest),
                    (663, 'I authorize my saved signature for this exact document version.')]:
        c.drawString(48, y, line)
    c.drawImage(ImageReader(BytesIO(signature)),48,554,width=230,height=80,preserveAspectRatio=True,mask='auto')
    c.line(48,540,300,540)
    c.drawString(48,522,name[:90])
    c.setFont('Helvetica',8)
    c.drawString(48,494,'Electronic signature authorization record. SAFE conversion remains pending.')
    c.save()
    page.seek(0)
    writer.add_page(PdfReader(page).pages[0])
    out = BytesIO()
    writer.write(out)
    return out.getvalue()

async def _template_row(conn):
    row = await conn.fetchrow("""SELECT * FROM investor_safe_templates WHERE template_key=$1
        AND active ORDER BY version DESC LIMIT 1""", TEMPLATE_KEY)
    if not row:
        raise HTTPException(503, 'No approved SAFE template is active.')
    return row

async def request_pack(subject, subscription_id, confirm_safe_basis=False, terms=None):
    if not isinstance(subscription_id,str) or not 1 <= len(subscription_id) <= 100:
        raise HTTPException(422, 'Select a subscription.')
    async with db_connection() as conn:
        async with conn.transaction():
            if not await super_admin(conn,subject):
                raise HTTPException(403, 'Only a Super Admin can request a CEO signing pack.')
            ceo = await ceo_identity(conn)
            sub = await conn.fetchrow('SELECT * FROM share_subscriptions WHERE subscription_id=$1 FOR UPDATE', subscription_id)
            if not sub or sub['status'] in ('cancelled','withdrawn','rejected'):
                raise HTTPException(404, 'An active subscription was not found.')
            if 'safe' not in str(sub['instrument_type'] or '').lower():
                if confirm_safe_basis is not True:
                    raise HTTPException(409, 'Confirm that this subscription is governed by the approved SAFE before proceeding.')
                issued = await conn.fetchval("SELECT EXISTS(SELECT 1 FROM share_certificates WHERE subscription_id=$1 AND status='active')",sub['id'])
                if issued:
                    raise HTTPException(409, 'This subscription already has an active certificate. Reconcile the instrument first.')
                await conn.execute("UPDATE share_subscriptions SET instrument_type='safe' WHERE subscription_id=$1",subscription_id)
                await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                    VALUES($1,'investment.safe_basis_confirmed','subscription',$2,'{}'::jsonb)''',subject,subscription_id)
                sub = await conn.fetchrow('SELECT * FROM share_subscriptions WHERE subscription_id=$1',subscription_id)
            template = await _template_row(conn)
            reference = await allocate_reference(conn, subscription_id)
            sub = await hydrate(conn, sub, reference)
            topup = '-' in reference
            terms = terms or {}
            if topup:
                if not isinstance(terms,dict) or not isinstance(terms.get('bonus_units'),int) or isinstance(terms.get('bonus_units'),bool) or not 0 <= terms['bonus_units'] <= 100000000:
                    raise HTTPException(422, 'Enter the agreed top-up bonus units, including zero if none.')
                for field in ('allocation_terms','minimum_terms'):
                    if not isinstance(terms.get(field),str) or not 1 <= len(terms[field].strip()) <= 2000:
                        raise HTTPException(422, 'Enter the agreed top-up allocation and minimum terms.')
                terms = {k:terms[k] for k in ('bonus_units','allocation_terms','minimum_terms')}
            else:
                terms = {}
            fingerprint = source_hash(sub, template, terms)
            old = await conn.fetchrow("""SELECT * FROM investor_signing_packs
                WHERE subscription_id=$1 AND status<>'superseded' FOR UPDATE""", subscription_id)
            if old and old['source_hash'] == fingerprint and old['status'] != 'needs_review':
                return {'id':str(old['id']),'status':old['status'],'version':old['version'],'document_reference':old['document_reference'],'existing':True}
            # Populate only the approved reusable SAFE. Never change payment or ownership.
            _template(template)  # Verify the approved text version alongside the Word source.
            values = safe_values(sub,reference,datetime.now(timezone.utc).strftime('%d %B %Y'))
            if topup:
                principal, sequence = reference.rsplit('-',1)
                values.update({'PRINCIPAL_REFERENCE':principal,'TOPUP_SEQUENCE':str(int(sequence)),
                    'BONUS_UNITS':f"{terms['bonus_units']:,}",'ALLOCATION_TERMS':terms['allocation_terms'],
                    'MINIMUM_TERMS':terms['minimum_terms']})
            word = await run_in_threadpool(fill_word,values,topup)
            safe = await word_to_pdf(word,'Citizen SAFE working copy '+reference)
            certificate = await run_in_threadpool(fill_certificate,sub['full_name'],int(sub['num_shares'])+terms.get('bonus_units',0),reference)
            pack_id = uuid.uuid4()
            base = 'ceo-signing/' + pack_id.hex + '/'
            await run_in_threadpool(runtime.storage.binary.put,base+'safe.pdf',safe)
            await run_in_threadpool(runtime.storage.binary.put,base+'certificate.pdf',certificate)
            version = 1 if not old else old['version']+1
            if old:
                await conn.execute("UPDATE investor_signing_packs SET status='superseded',updated_at=now() WHERE id=$1",old['id'])
            await conn.execute("""INSERT INTO investor_signing_packs(id,subscription_id,version,document_reference,terms,signer_subject,
                requested_by,source_hash,status,safe_key,safe_hash,certificate_key,certificate_hash)
                VALUES($1,$2,$3,$4,$5::jsonb,$6,$7,$8,'awaiting_ceo',$9,$10,$11,$12)""",pack_id,subscription_id,version,reference,json.dumps(terms),
                ceo['user_id'],subject,fingerprint,base+'safe.pdf',SHA(safe),base+'certificate.pdf',SHA(certificate))
            url = get_frontend_path('/document-signing?pack='+str(pack_id))
            title = 'Documents ready for your signature'
            body = render_email(title, '<p>Hi '+escape(ceo['full_name'] or 'Tumi')+
                ',</p><p>Please review the SAFE and conditional certificate for subscription '+
                escape(subscription_id)+'. Payment may still be outstanding. The certificate does not confirm conversion or issued shares.</p>'+
                '<p>'+button('Review and sign documents',url)+'</p><p>Sign in to your authorised CEO account to review and approve both PDFs.</p>')
            await enqueue_email(ceo['email'],ceo['full_name'] or 'CEO',subject=title,body_html=body,
                recipient_id=ceo['user_id'],created_by=subject,conn=conn,priority='high',
                dedupe_key='ceo-signing-request:'+str(pack_id))
            await conn.execute("""INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                VALUES($1,'investment.signing_requested','subscription',$2,$3::jsonb)""",subject,subscription_id,
                json.dumps({'pack_id':str(pack_id),'version':version}))
            return {'id':str(pack_id),'status':'awaiting_ceo','version':version,'document_reference':reference,'existing':False}

def parse_terms(value):
    return json.loads(value) if isinstance(value,str) else (value or {})


def pack_uuid(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError):
        raise HTTPException(422, 'Select a valid signing pack.') from None

async def _pack(conn, pack_id, user):
    row = await conn.fetchrow('SELECT * FROM investor_signing_packs WHERE id=$1',pack_uuid(pack_id))
    if not row:
        raise HTTPException(404, 'Signing pack not found.')
    if row['signer_subject'] == user.sub:
        if not user.email_verified or (user.email or '').lower() not in CEO_EMAILS:
            raise HTTPException(403, 'Sign in with the verified CEO account.')
    elif not await super_admin(conn,user.sub):
        raise HTTPException(403, 'You cannot access this signing pack.')
    return row

async def pack_details(user, pack_id):
    async with db_connection() as conn:
        row = await _pack(conn,pack_id,user)
        return {key:row[key] for key in ('subscription_id','document_reference','version','status','safe_hash',
            'certificate_hash','drive_url','last_issue')} | {'id':str(row['id']),
            'can_sign':user.sub == row['signer_subject'] and row['status']=='awaiting_ceo'}

async def pack_pdf(user, pack_id, kind):
    if kind not in ('safe','certificate'):
        raise HTTPException(404, 'Document not found.')
    async with db_connection() as conn:
        row = await _pack(conn,pack_id,user)
    signed_key = row['signed_'+kind+'_key']
    key = signed_key or row[kind+'_key']
    expected = row['signed_'+kind+'_hash'] if signed_key else row[kind+'_hash']
    data = await run_in_threadpool(runtime.storage.binary.get,key)
    if SHA(data) != expected:
        raise HTTPException(503, 'Document integrity check failed. Contact an administrator.')
    return Response(data,media_type='application/pdf',headers={**PRIVATE_HEADERS,
        'Content-Disposition':'inline; filename="'+kind+'.pdf"'})

async def sign_pack(user, pack_id, safe_hash, certificate_hash, authorize):
    if authorize is not True:
        raise HTTPException(422, 'Confirm your authorization for both documents.')
    async with db_connection() as conn:
        async with conn.transaction():
            row = await _pack(conn,pack_id,user)
            # Lock before checking state to make repeated requests safe.
            row = await conn.fetchrow('SELECT * FROM investor_signing_packs WHERE id=$1 FOR UPDATE',row['id'])
            ceo = await ceo_identity(conn)
            if user.sub != row['signer_subject'] or user.sub != ceo['user_id'] or not user.email_verified:
                raise HTTPException(403, 'Only the configured CEO can authorize these signatures.')
            if row['status'] != 'awaiting_ceo':
                raise HTTPException(409, 'This version is no longer awaiting signature.')
            if (safe_hash,certificate_hash) != (row['safe_hash'],row['certificate_hash']):
                raise HTTPException(409, 'Review the latest document versions before signing.')
            sub = await conn.fetchrow('SELECT * FROM share_subscriptions WHERE subscription_id=$1 FOR UPDATE',row['subscription_id'])
            template = await _template_row(conn)
            if sub:
                sub = await hydrate(conn,sub,row['document_reference'])
            if not sub or source_hash(sub,template,parse_terms(row['terms'])) != row['source_hash']:
                raise HTTPException(409, 'Subscription details changed. Ask the administrator to prepare a new version.')
            signature = await conn.fetchrow('SELECT storage_key,image_sha256 FROM investor_signature_profiles WHERE user_id=$1',user.sub)
            if not signature:
                raise HTTPException(409, 'Save your document signature in your profile first.')
            image = await run_in_threadpool(runtime.storage.binary.get,signature['storage_key'])
            if SHA(image) != signature['image_sha256']:
                raise HTTPException(503, 'Saved signature integrity check failed. Save it again.')
            now = datetime.now(timezone.utc)
            signed = {}
            for kind in ('safe','certificate'):
                original = await run_in_threadpool(runtime.storage.binary.get,row[kind+'_key'])
                if SHA(original) != row[kind+'_hash']:
                    raise HTTPException(503, 'Document integrity check failed.')
                pdf = await run_in_threadpool(signed_pdf,original,image,ceo['full_name'] or 'Tumi Phafane',
                                              now,row[kind+'_hash'],kind)
                key = 'ceo-signing/'+row['id'].hex+'/'+kind+'-signed.pdf'
                await run_in_threadpool(runtime.storage.binary.put,key,pdf)
                signed[kind] = (key,SHA(pdf))
            await conn.execute("""UPDATE investor_signing_packs SET status='signed',signed_at=$1,signature_hash=$2,
                signed_safe_key=$3,signed_safe_hash=$4,signed_certificate_key=$5,signed_certificate_hash=$6,
                updated_at=now() WHERE id=$7""",now,signature['image_sha256'],*signed['safe'],*signed['certificate'],row['id'])
            await conn.execute("""INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                VALUES($1,'investment.ceo_signed','signing_pack',$2,$3::jsonb)""",user.sub,str(row['id']),
                json.dumps({'safe_hash':safe_hash,'certificate_hash':certificate_hash,
                            'signature_hash':signature['image_sha256'],'authorized_at':now.isoformat()}))
    return {'signed':True,'status':'signed','message':'Signed. Private Drive filing and investor delivery are queued.'}
