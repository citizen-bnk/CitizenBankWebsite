"""Approved SAFE template, private investor signature, and per-copy authorization."""
import base64
import hashlib
import html
import json
import re
import uuid
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

from fastapi import HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, KeepTogether, PageBreak
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader

from app import runtime
from app.libs.database import db_connection

TEMPLATE_FILE = Path(__file__).resolve().parents[1] / 'assets' / 'safe-new-subscription-v2.txt'
TEMPLATE_KEY = 'new_subscription'
TEMPLATE_SOURCE = 'https://drive.google.com/file/d/1G2qZ12AYHcAlFiA1ctZOl5h6JKug_tdW/view'
SHA = lambda data: hashlib.sha256(data).hexdigest()
PRIVATE_HEADERS = {'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'}


async def _admin(conn, user_id):
    return await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id
        WHERE ur.user_id=$1 AND r.role_name IN ('admin','super_admin'))""", user_id)


def _template(template):
    raw = TEMPLATE_FILE.read_bytes().replace(b"\r\n", b"\n")
    if SHA(raw) != template['source_sha256']:
        raise HTTPException(503, 'The approved SAFE template differs from its recorded version. Ask an administrator to restore it.')
    return raw.decode('utf-8-sig')


def _fill(template, subscription):
    required = {
        'INVESTOR_NAME': subscription['full_name'],
        'INVESTOR_EMAIL': subscription['email'],
        'INVESTOR_PHONE': subscription['phone'],
        'INVESTOR_ID': subscription['id_number'],
        'INVESTOR_ADDRESS': ', '.join(str(subscription[k]).strip() for k in
            ('street_address','city','state_province','postal_code','country') if subscription[k]),
        'AMOUNT': subscription['total_amount'],
        'PURCHASED_UNITS': subscription['num_shares'],
    }
    missing = [key.replace('INVESTOR_','').replace('_',' ').lower() for key, value in required.items()
               if value is None or str(value).strip() == '']
    if missing:
        raise HTTPException(409, 'Complete the subscription’s ' + ', '.join(missing) + ' before preparing its SAFE.')
    price = subscription['price_per_share']
    if not subscription['num_shares'] or subscription['num_shares'] <= 0:
        raise HTTPException(409, 'Set a positive reference unit count before preparing its SAFE.')
    if price is None:
        price = float(subscription['total_amount']) / int(subscription['num_shares'])
    if not price or price <= 0:
        raise HTTPException(409, 'Set a valid subscription reference price before preparing its SAFE.')
    reference = subscription['source_reference'] or subscription['certificate_number'] or subscription['subscription_id']
    values = {**required,
        'REFERENCE': reference,
        'CURRENCY': subscription['currency'] or 'ZAR',
        'UNIT_PRICE': f'{float(price):,.2f}',
        'PURCHASED_UNITS': f"{int(subscription['num_shares']):,}",
        'PREPARED_DATE': datetime.now(timezone.utc).strftime('%d %B %Y'),
        'PAYMENT_SUMMARY': f"Received: {subscription['currency'] or 'ZAR'} {float(subscription['amount_paid'] or 0):,.2f}. "
            f"Outstanding: {subscription['currency'] or 'ZAR'} {max(0,float(subscription['total_amount'])-float(subscription['amount_paid'] or 0)):,.2f}.",
        'AMOUNT': f"{float(subscription['total_amount']):,.2f}",
    }
    result = re.sub(r'\{\{([A-Z_]+)\}\}', lambda match: str(values[match.group(1)]), template)
    if '{{' in result:
        raise HTTPException(503, 'The approved SAFE contains an unsupported field. Ask an administrator to review the template.')
    return result


def _pdf(text, version):
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=A4, leftMargin=49, rightMargin=49,
                            topMargin=54, bottomMargin=54, title='Citizen Digital SAFE Note')
    body = ParagraphStyle('body', fontName='Helvetica', fontSize=9.4, leading=14, spaceAfter=5)
    heading = ParagraphStyle('heading', parent=body, fontName='Helvetica-Bold', fontSize=11.5,
                             leading=15, spaceBefore=11, spaceAfter=5, keepWithNext=True)
    title = ParagraphStyle('title', parent=heading, fontSize=15, leading=19, alignment=1)
    small = ParagraphStyle('small', parent=body, fontSize=8, textColor=colors.HexColor('#45526b'))
    story = []
    for index, line in enumerate(text.splitlines()):
        line = line.strip()
        if not line:
            story.append(Spacer(1, 4))
            continue
        if line == 'SIGNATURES':
            story.append(PageBreak())
        style = title if index < 5 and (line.startswith('SIMPLE AGREEMENT') or line == '(SAFE NOTE)') else (
            heading if line == 'SIGNATURES' or re.match(r'^\d+\. [A-Z]',line) or line == 'PARTIES' else body)
        story.append(Paragraph(html.escape(line), style))
    story.append(Spacer(1, 18))
    story.append(Paragraph('Approved SAFE template v' + str(version) +
        '. Investor authorization, if given, is appended as a separate page and recorded against this PDF version.', small))
    doc.build(story)
    return output.getvalue()


def _signature_png(value):
    if not isinstance(value, str) or len(value) > 380000:
        raise HTTPException(422, 'Draw a signature under 250 KB and try again.')
    value = value.removeprefix('data:image/png;base64,')
    try:
        data = base64.b64decode(value, validate=True)
        if len(data) > 256000 or not data.startswith(b'\x89PNG\r\n\x1a\n'):
            raise ValueError()
        image = Image.open(BytesIO(data))
        image.verify()
        image = Image.open(BytesIO(data))
        if not (100 <= image.width <= 1800 and 40 <= image.height <= 900):
            raise ValueError()
    except Exception:
        raise HTTPException(422, 'The signature must be a valid PNG image under 250 KB.') from None
    return data


def _signed_pdf(original, signature, user_name, signed_at, original_sha):
    reader = PdfReader(BytesIO(original))
    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    page = BytesIO()
    c = canvas.Canvas(page, pagesize=A4)
    c.setFillColor(colors.HexColor('#102a62'))
    c.setFont('Helvetica-Bold', 16)
    c.drawString(48, 790, 'Investor signing authorization')
    c.setFillColor(colors.black)
    c.setFont('Helvetica', 10)
    c.drawString(48, 754, 'Investor: ' + user_name[:90])
    c.drawString(48, 733, 'Authorized at: ' + signed_at.strftime('%Y-%m-%d %H:%M:%S UTC'))
    c.drawString(48, 712, 'Document SHA-256: ' + original_sha)
    c.drawString(48, 681, 'I authorize my saved signature to be applied to this exact SAFE version.')
    c.drawImage(ImageReader(BytesIO(signature)), 48, 574, width=230, height=80,
                preserveAspectRatio=True, mask='auto')
    c.line(48, 560, 295, 560)
    c.drawString(48, 542, user_name[:90])
    c.setFont('Helvetica', 8)
    c.drawString(48, 512, 'This page records an electronic signature image and audit authorization.')
    c.save()
    page.seek(0)
    writer.add_page(PdfReader(page).pages[0])
    writer.add_metadata({'/Title':'Citizen Digital SAFE Note — investor signed',
                         '/Subject':'Investor-authorized signature for document SHA-256 ' + original_sha})
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


async def signature_status(user_id):
    async with db_connection() as conn:
        row = await conn.fetchrow('SELECT updated_at,image_sha256 FROM investor_signature_profiles WHERE user_id=$1',user_id)
    return {'saved': bool(row), 'updated_at': row['updated_at'].isoformat() if row else None}


async def save_signature(user_id, encoded):
    image = _signature_png(encoded)
    digest = SHA(image)
    key = f'investor-signatures/{user_id}/{uuid.uuid4().hex}.png'
    async with db_connection() as conn:
        if not await conn.fetchval('SELECT 1 FROM user_profiles WHERE user_id=$1',user_id):
            raise HTTPException(409,'Complete your basic profile before saving a signature.')
    await run_in_threadpool(runtime.storage.binary.put,key,image)
    async with db_connection() as conn:
        async with conn.transaction():
            await conn.execute("""INSERT INTO investor_signature_profiles(user_id,storage_key,image_sha256)
                VALUES($1,$2,$3) ON CONFLICT(user_id) DO UPDATE SET storage_key=$2,image_sha256=$3,updated_at=now()""",
                user_id,key,digest)
            await conn.execute("""INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                VALUES($1,'investor.signature_saved','user',$1,$2::jsonb)""",user_id,json.dumps({'sha256':digest}))
    return {'saved':True}


async def signature_preview(user_id):
    async with db_connection() as conn:
        key = await conn.fetchval('SELECT storage_key FROM investor_signature_profiles WHERE user_id=$1',user_id)
    if not key:
        raise HTTPException(404,'Save a signature in your profile first.')
    try:
        data = await run_in_threadpool(runtime.storage.binary.get,key)
    except FileNotFoundError:
        raise HTTPException(404,'Saved signature file unavailable. Draw and save it again.') from None
    return Response(data,media_type='image/png',headers=PRIVATE_HEADERS)


async def document_list(user_id):
    async with db_connection() as conn:
        admin = await _admin(conn,user_id)
        rows = await conn.fetch("""SELECT d.id::text,d.subscription_id,d.version,d.status,d.pdf_sha256,
                d.prepared_at,d.investor_signed_at,s.full_name,s.instrument_type
                FROM investor_safe_documents d JOIN share_subscriptions s ON s.subscription_id=d.subscription_id
                WHERE d.investor_user_id=$1 OR ($2 AND d.prepared_by=$1)
                ORDER BY d.prepared_at DESC LIMIT 100""",user_id,admin)
        eligible = await conn.fetch("""SELECT s.subscription_id,s.full_name,s.total_amount,s.currency
            FROM share_subscriptions s
            WHERE (s.user_id=$1 OR EXISTS(SELECT 1 FROM platform.identity_mapping m
                WHERE m.person_id=s.investor_person_id AND m.provider='stack_auth'
                AND m.subject=$1 AND m.status='verified'))
            AND lower(coalesce(s.instrument_type,'')) LIKE '%safe%'
            AND s.status!='cancelled'
            ORDER BY s.created_at DESC LIMIT 50""",user_id)
    return {'documents':[dict(row) for row in rows],
            'subscriptions':[dict(row) for row in eligible], 'template_source':TEMPLATE_SOURCE}


async def prepare(user_id, subscription_id, revise=False):
    if not isinstance(subscription_id,str) or len(subscription_id)>100:
        raise HTTPException(422,'Select a subscription.')
    async with db_connection() as conn:
        async with conn.transaction():
            subscription = await conn.fetchrow('SELECT * FROM share_subscriptions WHERE subscription_id=$1 FOR UPDATE',subscription_id)
            if not subscription:
                raise HTTPException(404,'Subscription unavailable.')
            admin = await _admin(conn,user_id)
            recipient = subscription['user_id'] or await conn.fetchval("""SELECT m.subject
                FROM platform.identity_mapping m WHERE m.person_id=$1 AND m.provider='stack_auth'
                AND m.status='verified' LIMIT 1""",subscription['investor_person_id'])
            if not recipient:
                raise HTTPException(409,'Link the investor to a verified account before preparing a signable SAFE.')
            if user_id != recipient and not admin:
                raise HTTPException(403,'You cannot prepare another investor’s SAFE.')
            if 'safe' not in str(subscription['instrument_type'] or '').lower():
                raise HTTPException(409,'This is an ordinary-share subscription. A SAFE Note cannot be issued for a different investment instrument.')
            template = await conn.fetchrow("""SELECT * FROM investor_safe_templates
                WHERE template_key=$1 AND active ORDER BY version DESC LIMIT 1""",TEMPLATE_KEY)
            if not template:
                raise HTTPException(503,'No approved SAFE template is active.')
            filled = _fill(_template(template),subscription)
            data_sha = SHA(filled.encode())
            previous = await conn.fetchrow("""SELECT * FROM investor_safe_documents
                WHERE subscription_id=$1 ORDER BY version DESC LIMIT 1 FOR UPDATE""",subscription_id)
            if previous and previous['data_sha256']==data_sha and previous['status']!='superseded':
                return {'id':str(previous['id']),'version':previous['version'],'status':previous['status'],'existing':True}
            if previous and previous['status']=='investor_signed' and not (admin and revise):
                raise HTTPException(409,'This SAFE was signed. An administrator must create and review a new version.')
            pdf = await run_in_threadpool(_pdf,filled,template['version'])
            new_id = uuid.uuid4()
            key = f'investor-safe/{subscription_id}/{new_id.hex}.pdf'
            await run_in_threadpool(runtime.storage.binary.put,key,pdf)
            if previous:
                await conn.execute("UPDATE investor_safe_documents SET status='superseded' WHERE id=$1",previous['id'])
            version = 1 if not previous else previous['version']+1
            await conn.execute("""INSERT INTO investor_safe_documents(id,subscription_id,version,
                template_key,template_version,template_sha256,investor_user_id,prepared_by,storage_key,data_sha256,pdf_sha256)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)""",new_id,subscription_id,version,
                TEMPLATE_KEY,template['version'],template['source_sha256'],recipient,user_id,key,data_sha,SHA(pdf))
            await conn.execute("""INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                VALUES($1,'investor.safe_prepared','subscription',$2,$3::jsonb)""",user_id,subscription_id,
                json.dumps({'document_id':str(new_id),'version':version,'template_version':template['version']}))
            return {'id':str(new_id),'version':version,'status':'awaiting_investor_signature','existing':False}


async def _document(conn,user_id,document_id):
    try:
        key = uuid.UUID(document_id)
    except (TypeError,ValueError):
        raise HTTPException(422,'Select a SAFE document.') from None
    document = await conn.fetchrow("""SELECT d.*,s.full_name,s.updated_at AS subscription_updated_at FROM investor_safe_documents d
        JOIN share_subscriptions s ON s.subscription_id=d.subscription_id WHERE d.id=$1""",key)
    if not document:
        raise HTTPException(404,'SAFE document unavailable.')
    if document['investor_user_id']!=user_id and not await _admin(conn,user_id):
        raise HTTPException(403,'You cannot open another investor’s SAFE.')
    return document


async def view_document(user_id,document_id):
    async with db_connection() as conn:
        document = await _document(conn,user_id,document_id)
    key = document['signed_storage_key'] or document['storage_key']
    try:
        pdf = await run_in_threadpool(runtime.storage.binary.get,key)
    except FileNotFoundError:
        raise HTTPException(404,'This SAFE file is unavailable. Ask an administrator to restore or regenerate it.') from None
    if SHA(pdf)!=(document['signed_pdf_sha256'] or document['pdf_sha256']):
        raise HTTPException(503,'Document integrity check failed. Ask an administrator to review the file.')
    return Response(pdf,media_type='application/pdf',headers={
        **PRIVATE_HEADERS,'Content-Disposition':'inline; filename="citizen-safe-note.pdf"'})


async def sign_document(user_id,document_id,accepted_hash,authorize):
    if authorize is not True:
        raise HTTPException(422,'Confirm that this signature may be applied to this document.')
    async with db_connection() as conn:
        async with conn.transaction():
            document = await _document(conn,user_id,document_id)
            if document['investor_user_id']!=user_id:
                raise HTTPException(403,'Only the investor can authorize their signature.')
            if document['status']!='awaiting_investor_signature':
                raise HTTPException(409,'This SAFE version cannot be signed again. Reload the document list.')
            if document['subscription_updated_at'] and document['subscription_updated_at']>document['prepared_at']:
                raise HTTPException(409,'The subscription changed after this SAFE was prepared. Ask an administrator to prepare a new version.')
            if accepted_hash!=document['pdf_sha256']:
                raise HTTPException(409,'The document changed. Open the latest PDF and approve it again.')
            signature = await conn.fetchrow("""SELECT storage_key,image_sha256 FROM investor_signature_profiles
                WHERE user_id=$1""",user_id)
            if not signature:
                raise HTTPException(409,'Save a signature under your profile before signing this SAFE.')
            original = await run_in_threadpool(runtime.storage.binary.get,document['storage_key'])
            if SHA(original)!=document['pdf_sha256']:
                raise HTTPException(503,'Document integrity check failed. Ask an administrator to review the file.')
            image = await run_in_threadpool(runtime.storage.binary.get,signature['storage_key'])
            if SHA(image)!=signature['image_sha256']:
                raise HTTPException(503,'Saved signature integrity check failed. Save your signature again.')
            now = datetime.now(timezone.utc)
            signed = await run_in_threadpool(_signed_pdf,original,image,document['full_name'],now,document['pdf_sha256'])
            key = f"investor-safe/{document['subscription_id']}/{document['id'].hex}-investor-signed.pdf"
            await run_in_threadpool(runtime.storage.binary.put,key,signed)
            result = await conn.execute("""UPDATE investor_safe_documents SET status='investor_signed',
                investor_signed_at=$1,signature_sha256=$2,signed_storage_key=$3,signed_pdf_sha256=$4
                WHERE id=$5 AND status='awaiting_investor_signature'""",now,signature['image_sha256'],key,SHA(signed),document['id'])
            if result!='UPDATE 1':
                raise HTTPException(409,'This SAFE version was already signed. Reload the document list.')
            await conn.execute("""INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                VALUES($1,'investor.safe_signed','safe_document',$2,$3::jsonb)""",user_id,str(document['id']),
                json.dumps({'original_sha256':document['pdf_sha256'],'signed_sha256':SHA(signed),
                            'signature_sha256':signature['image_sha256'],'authorized_at':now.isoformat()}))
    return {'signed':True,'id':document_id}
