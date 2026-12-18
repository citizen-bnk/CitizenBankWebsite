"""Instalment plans and a controlled, auditable withdrawal process.

No timer forfeits shares. Service, signing and final reconciliation are separate
events. A SAFE reference is never treated as a converted share.
"""
import json
import re
import textwrap
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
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
from app.libs.database import db_connection, db_transaction
from app.libs.email_brand import button, render_email
from app.libs.email_queue import enqueue_email
from app.libs.url_helpers import get_frontend_path

LOCAL = timezone(timedelta(hours=2))
TOKENS = {'name','subscription','reference','amount','deadline','jurisdiction'}
TERMINAL = {'withdrawn','cancelled'}
PRIVATE = {'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'}


def today():
    return datetime.now(LOCAL).date()


def parse_date(value):
    try:
        return date.fromisoformat(str(value))
    except (ValueError, TypeError):
        raise HTTPException(422, 'Use a valid date in YYYY-MM-DD format.') from None


def money(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0 or amount > Decimal('9999999999999999.99') or amount != amount.quantize(Decimal('.01')):
            raise ValueError()
        return amount
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(422, 'Enter a positive amount with at most two decimal places.') from None


def working_deadline(served, holidays, start, end, days=14):
    """Count clear working days after service, excluding weekends and gazetted holidays."""
    if not start <= served <= end:
        raise HTTPException(409, 'The approved holiday calendar does not cover the service date.')
    current, counted = served, 0
    while counted < days:
        current += timedelta(days=1)
        if current > end:
            raise HTTPException(409, 'Extend the approved holiday calendar through the deadline first.')
        if current.weekday() < 5 and current not in holidays:
            counted += 1
    return current


def check_template(text):
    if not isinstance(text, str) or not 30 <= len(text.strip()) <= 12000:
        raise HTTPException(422, 'Enter the approved document text (30–12,000 characters).')
    found = set(re.findall(r'\{\{([^{}]+)\}\}', text))
    if found - TOKENS or '{{' in re.sub(r'\{\{[^{}]+\}\}', '', text) or '}}' in re.sub(r'\{\{[^{}]+\}\}', '', text):
        raise HTTPException(422, 'Use only the supported document placeholders.')
    if not {'name','subscription','amount','deadline'} <= found:
        raise HTTPException(422, 'Include name, subscription, amount and deadline placeholders.')
    return text.strip()


def render_template(text, values):
    return re.sub(r'\{\{([a-z_]+)\}\}', lambda m: str(values[m.group(1)]), text)


def digest(data):
    return sha256(data).hexdigest()


def document_pdf(title, text, document_id):
    out = BytesIO()
    pdf = canvas.Canvas(out, pagesize=A4)
    pdf.setTitle(title)
    y = 0
    def heading():
        pdf.setFillColorRGB(.06,.16,.36)
        pdf.setFont('Helvetica-Bold',15)
        pdf.drawString(48,790,'Citizen Digital Ltd')
        pdf.setFont('Helvetica-Bold',12)
        pdf.drawString(48,765,title)
        pdf.setFont('Helvetica',8)
        pdf.drawString(48,748,'Document reference: '+str(document_id))
    heading()
    y = 724
    pdf.setFont('Helvetica',10)
    for paragraph in text.splitlines():
        for line in textwrap.wrap(paragraph, 92) or ['']:
            if y < 55:
                pdf.showPage()
                heading()
                pdf.setFont('Helvetica',10)
                y = 724
            pdf.drawString(48,y,line)
            y -= 15
        y -= 5
    pdf.save()
    return out.getvalue()


def signed_pdf(original, image, name, when, original_hash):
    writer = PdfWriter()
    for page in PdfReader(BytesIO(original)).pages:
        writer.add_page(page)
    out = BytesIO()
    page = canvas.Canvas(out, pagesize=A4)
    page.setFont('Helvetica-Bold',15)
    page.drawString(48,790,'Withdrawal agreement signature authorization')
    page.setFont('Helvetica',10)
    page.drawString(48,756,'Signer: '+name[:90])
    page.drawString(48,735,'Authorized at: '+when.isoformat())
    page.drawString(48,714,'Original SHA-256: '+original_hash)
    page.drawString(48,684,'I authorize my saved signature on this exact agreement.')
    page.drawImage(ImageReader(BytesIO(image)),48,576,width=220,height=80,preserveAspectRatio=True,mask='auto')
    page.save()
    out.seek(0)
    writer.add_page(PdfReader(out).pages[0])
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


async def audit(conn, actor, action, target, detail):
    await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
        VALUES($1,$2,'payment_arrangement',$3,$4::jsonb)''',
        actor, 'investment.arrangement_'+action, str(target), json.dumps(detail, default=str))


async def policy(conn, lock=False):
    row = await conn.fetchrow('SELECT * FROM investment_withdrawal_policy WHERE singleton=true'+(' FOR SHARE' if lock else ''))
    if not row:
        raise HTTPException(409, 'Approve the withdrawal templates and working-day calendar in Settings first.')
    return row


async def save_policy(data, actor):
    if data.get('approved') is not True or data.get('jurisdiction') not in ('LS','ZA'):
        raise HTTPException(422, 'Confirm the approved jurisdiction, templates and holiday calendar.')
    start, end = parse_date(data.get('calendar_from')), parse_date(data.get('calendar_through'))
    if end < start or end-start > timedelta(days=1096):
        raise HTTPException(422, 'Select a calendar period of up to three years.')
    raw = data.get('holidays', [])
    if not isinstance(raw,list) or len(raw)>100:
        raise HTTPException(422,'Provide a list of gazetted holiday dates.')
    holidays = sorted(set(parse_date(v) for v in raw))
    if any(not start<=d<=end for d in holidays):
        raise HTTPException(422,'Holiday dates must fall inside the calendar period.')
    notice, agreement = check_template(data.get('notice_template')), check_template(data.get('agreement_template'))
    async with db_transaction() as conn:
        version = await conn.fetchval('''INSERT INTO investment_withdrawal_policy
            (singleton,jurisdiction,calendar_from,calendar_through,holidays,notice_template,agreement_template,version,approved_by)
            VALUES(true,$1,$2,$3,$4,$5,$6,1,$7) ON CONFLICT(singleton) DO UPDATE SET
            jurisdiction=EXCLUDED.jurisdiction,calendar_from=EXCLUDED.calendar_from,calendar_through=EXCLUDED.calendar_through,
            holidays=EXCLUDED.holidays,notice_template=EXCLUDED.notice_template,agreement_template=EXCLUDED.agreement_template,
            version=investment_withdrawal_policy.version+1,approved_by=EXCLUDED.approved_by,approved_at=now()
            RETURNING version''',data['jurisdiction'],start,end,holidays,notice,agreement,actor)
        await audit(conn,actor,'policy_approved','policy',{'version':version})
    return {'saved':True,'version':version}


async def create_arrangement(data, actor):
    subscription = str(data.get('subscription_id') or '').strip()
    rows = data.get('instalments')
    agreed = parse_date(data.get('agreed_at'))
    reference=str(data.get('agreement_reference') or '').strip()
    if not 10<=len(reference)<=1000:
        raise HTTPException(422,'Record the agreed payment terms or their evidence reference.')
    if not subscription or len(subscription)>100 or not isinstance(rows,list) or not 1<=len(rows)<=60 or agreed>today():
        raise HTTPException(422, 'Select a subscription, agreement date and instalments.')
    schedule = [(parse_date(r.get('due_on')),money(r.get('amount'))) for r in rows if isinstance(r,dict)]
    if len(schedule)!=len(rows) or any(d<agreed for d,_ in schedule) or any(schedule[i][0]>=schedule[i+1][0] for i in range(len(schedule)-1)):
        raise HTTPException(422, 'Enter instalments in date order, with one date per instalment.')
    total = sum(a for _,a in schedule)
    async with db_transaction() as conn:
        s = await conn.fetchrow('''SELECT s.*,p.email AS verified_email,p.email_verified,p.status AS account_status
            FROM share_subscriptions s JOIN user_profiles p ON p.user_id=s.user_id
            WHERE s.subscription_id=$1 FOR UPDATE OF s''',subscription)
        if not s or s['account_status']!='active' or not s['email_verified'] or str(s['email']).lower()!=str(s['verified_email']).lower():
            raise HTTPException(409,'A verified, linked investor account is required.')
        if data.get('person_id') and str(s['investor_person_id'])!=str(data['person_id']):
            raise HTTPException(409,'This subscription is not linked to the selected investor.')
        balance = Decimal(str(s['total_amount']))-Decimal(str(s['amount_paid'] or 0))
        if s['status'] in ('completed','cancelled','withdrawn','rejected') or total!=balance:
            raise HTTPException(409, 'The instalments must equal the current outstanding balance.')
        if await conn.fetchval("SELECT 1 FROM investment_payment_arrangements WHERE subscription_id=$1 AND status<>'cancelled'",subscription):
            raise HTTPException(409,'An arrangement already exists for this subscription.')
        key = await conn.fetchval('''INSERT INTO investment_payment_arrangements
            (subscription_id,investor_user_id,agreed_at,agreed_total,created_by,agreement_reference,subscription_total)
            VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING id''',subscription,s['user_id'],agreed,total,actor,reference,s['total_amount'])
        for n,(due,amount) in enumerate(schedule,1):
            await conn.execute('''INSERT INTO investment_arrangement_instalments(arrangement_id,sequence,due_on,amount)
                VALUES($1,$2,$3,$4)''',key,n,due,amount)
        await conn.execute('''UPDATE subscription_payment_reminder_controls SET enabled=false,updated_at=now()
            WHERE subscription_id=$1''',subscription)
        await audit(conn,actor,'created',key,{'subscription':subscription,'total':total})
    return {'id':str(key),'status':'active'}


async def create_investor_arrangement(data, user):
    """Record the subscriber's full-balance payment date for follow-up."""
    actor=str(getattr(user,'sub',user))
    subscription=str(data.get('subscription_id') or '').strip()
    country=str(data.get('country') or '').upper()
    due=parse_date(data.get('due_on'))
    if not subscription or len(subscription)>100:
        raise HTTPException(422,'Choose a valid subscription.')
    if country not in {'ZA','LS'}:
        raise HTTPException(422,'Choose South Africa or Lesotho as your payment destination.')
    if due<=today() or due>today()+timedelta(days=365):
        raise HTTPException(422,'Choose a payment date in the next 12 months.')

    async with db_transaction() as conn:
        profile=await conn.fetchrow('''SELECT email,email_verified,status FROM user_profiles
            WHERE user_id=$1 FOR SHARE''',actor)
        if not profile or profile['status']!='active' or not profile['email_verified'] or not profile['email']:
            raise HTTPException(403,'Sign in with an active, verified Citizen account to save a payment date.')
        row=await conn.fetchrow('''SELECT s.* FROM share_subscriptions s
            WHERE s.subscription_id=$1 AND (s.user_id=$2 OR
              (s.user_id IS NULL AND lower(trim(s.email))=lower(trim($3)))) FOR UPDATE''',
            subscription,actor,profile['email'])
        if not row or str(row['email']).strip().lower()!=str(profile['email']).strip().lower():
            raise HTTPException(404,'This subscription is not linked to your verified account.')
        if row['user_id'] is None:
            await conn.execute('UPDATE share_subscriptions SET user_id=$1 WHERE subscription_id=$2',actor,subscription)
        if row['status'] in {'cancelled','completed','withdrawn','rejected'}:
            raise HTTPException(409,'This subscription is no longer open for payment.')
        if row.get('payment_proof_path') or row.get('payment_proof_verified'):
            raise HTTPException(409,'Payment proof is already under review. The team will update your balance after review.')
        suspended=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM investor_profiles
            WHERE provider_subject=$1 AND communications_suspended_at IS NOT NULL)''',actor)
        if suspended:
            raise HTTPException(403,'Investor communications are suspended. Contact Citizen support for help.')
        balance=Decimal(str(row['total_amount']))-Decimal(str(row['amount_paid'] or 0))
        if balance<=0:
            raise HTTPException(409,'There is no outstanding amount to arrange.')
        if await conn.fetchval("SELECT 1 FROM investment_payment_arrangements WHERE subscription_id=$1 AND status<>'cancelled'",subscription):
            raise HTTPException(409,'A payment date is already saved for this subscription. Contact support to change it.')

        terms=f"Investor self-service payment commitment; destination country: {country}; payment date: {due.isoformat()}."
        arrangement=await conn.fetchval('''INSERT INTO investment_payment_arrangements
            (subscription_id,investor_user_id,agreement_reference,subscription_total,status,agreed_at,
             agreed_total,created_by)
            VALUES($1,$2,$3,$4,'active',$5,$6,$2) RETURNING id''',
            subscription,actor,terms,row['total_amount'],today(),balance)
        await conn.execute('''INSERT INTO investment_arrangement_instalments(arrangement_id,sequence,due_on,amount)
            VALUES($1,1,$2,$3)''',arrangement,due,balance)
        await conn.execute('''UPDATE subscription_payment_reminder_controls SET enabled=false,updated_at=now()
            WHERE subscription_id=$1''',subscription)
        await audit(conn,actor,'investor_created',arrangement,{'subscription':subscription,'due_on':due,
            'amount':balance,'country':country})
    return {'saved':True,'status':'active','due_on':due.isoformat(),'amount':str(balance),
        'currency':row['purchase_currency'] or ('ZAR' if row['share_class']=='Class B' else 'LSL'),
        'message':'Your payment date is saved. We will remind you the day before, on the date, and follow up if payment remains outstanding.'}


def overdue(schedule, balance, agreed_total, as_of):
    """Apply payments to the oldest instalments. Return unpaid amounts past due."""
    paid = max(Decimal(0),Decimal(agreed_total)-Decimal(balance))
    due = Decimal(0)
    for row in schedule:
        amount = Decimal(row['amount'])
        allocated = min(paid,amount)
        paid -= allocated
        if row['due_on'] < as_of:
            due += amount-allocated
    return due


def schedule_progress(schedule, balance, agreed_total, as_of):
    paid=max(Decimal(0),Decimal(agreed_total)-Decimal(balance))
    result=[]
    for row in schedule:
        amount=Decimal(row['amount'])
        allocated=min(paid,amount)
        paid-=allocated
        remaining=amount-allocated
        state=('paid' if not remaining else 'overdue' if row['due_on']<as_of else
               'partial' if allocated else 'upcoming')
        result.append({**dict(row),'remaining':remaining,'state':state})
    return result


async def locked_case(conn, value):
    try:
        key = uuid.UUID(str(value))
    except (ValueError,TypeError):
        raise HTTPException(422,'Choose a valid payment arrangement.') from None
    row = await conn.fetchrow('''SELECT a.*,s.full_name,s.email,s.certificate_number,
        s.total_amount,s.amount_paid,s.purchase_currency,s.payment_proof_path,s.payment_proof_verified,s.status AS subscription_status,
        p.email_verified,p.status AS account_status,p.email AS account_email,i.communications_suspended_at
        FROM investment_payment_arrangements a JOIN share_subscriptions s USING(subscription_id)
        JOIN user_profiles p ON p.user_id=a.investor_user_id
        LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id
        WHERE a.id=$1 FOR UPDATE OF a,s''',key)
    if not row:
        raise HTTPException(404,'Payment arrangement not found.')
    schedule = await conn.fetch('''SELECT sequence,due_on,amount FROM investment_arrangement_instalments
        WHERE arrangement_id=$1 ORDER BY sequence''',key)
    balance = max(Decimal(0),Decimal(row['total_amount'])-Decimal(row['amount_paid'] or 0))
    if Decimal(row['total_amount'])!=Decimal(row['subscription_total']) or balance>Decimal(row['agreed_total']):
        raise HTTPException(409,'The subscription terms changed. Reconcile the arrangement before continuing.')
    due = overdue(schedule,balance,row['agreed_total'],today())
    return row,schedule,balance,due


async def queue_notice(data, actor):
    planned=parse_date(data.get('service_on'))
    if planned<today() or planned>today()+timedelta(days=7):
        raise HTTPException(422,'Choose a planned service date within the next seven days.')
    async with db_transaction() as conn:
        row,_,balance,due = await locked_case(conn,data.get('id'))
        if row['status'] not in ('active','notice_queued') or due<=0 or row['subscription_status'] in ('cancelled','withdrawn','rejected'):
            raise HTTPException(409,'Only an active arrangement with an overdue instalment can receive a notice.')
        if row['status']=='notice_queued' and row['planned_service_on']>=today():
            raise HTTPException(409,'A notice is already prepared for service. Record service or wait until its planned date has passed.')
        if row['payment_proof_path'] or row['payment_proof_verified']:
            raise HTTPException(409,'Reconcile existing payment evidence before issuing a notice.')
        if row['communications_suspended_at'] or not row['email_verified'] or row['account_status']!='active' or row['email'].lower()!=row['account_email'].lower():
            raise HTTPException(409,'Confirm the investor’s verified contact and communication status first.')
        p = await policy(conn,True)
        deadline = working_deadline(planned,p['holidays'],p['calendar_from'],p['calendar_through'])
        values = {'name':row['full_name'],'subscription':row['subscription_id'],
                  'reference':row['certificate_number'] or row['subscription_id'],
                  'amount':f"{row['purchase_currency'] or 'LSL'} {due:,.2f}",'deadline':str(deadline),
                  'jurisdiction':p['jurisdiction']}
        text = render_template(p['notice_template'],values)
        pdf = document_pdf('Sale of Share Allocation Withdrawal — notice',text,row['id'])
        key = f"investment-withdrawals/{row['id']}/notice-{digest(pdf)}.pdf"
        await run_in_threadpool(runtime.storage.binary.put,key,pdf)
        await conn.execute('''UPDATE investment_payment_arrangements SET status='notice_queued',policy_snapshot=$2::jsonb,
            notice_storage_key=$3,notice_sha256=$4,notice_queued_at=now(),planned_service_on=$5,updated_at=now() WHERE id=$1''',
            row['id'],json.dumps({'version':p['version'],'jurisdiction':p['jurisdiction'],
                'calendar_from':str(p['calendar_from']),'calendar_through':str(p['calendar_through']),
                'holidays':[str(d) for d in p['holidays']],'agreement_template':p['agreement_template'],
                'notice_values':values}),key,digest(pdf),planned)
        url = get_frontend_path('/my-subscriptions')
        html = render_email('Share allocation notice',f'<p>Hello {escape(row["full_name"])},</p>'
            f'<p>A notice concerning subscription {escape(row["subscription_id"])} is available in your investment portfolio. '
            'Please review it and contact us if you have paid or need to dispute the record.</p>'
            f'<p>{button("Review notice",url)}</p>')
        mail = await enqueue_email(row['email'],row['full_name'],subject='Share allocation notice',
            body_html=html,recipient_id=row['investor_user_id'],created_by='investment_arrangements',
            conn=conn,scheduled_for=datetime.combine(planned,time(9),tzinfo=LOCAL),
            dedupe_key=f"withdrawal-notice:{row['id']}:{planned}",communication_scope='investor')
        await audit(conn,actor,'notice_queued',row['id'],{'queue_id':mail['queue_id'],'deadline':deadline,'sha256':digest(pdf)})
    return {'status':'notice_queued','message':'Notice queued. Record confirmed service to start the 14 working days.'}


def snapshot(row):
    value = row['policy_snapshot']
    return json.loads(value) if isinstance(value,str) else value


async def record_service(data, actor):
    served = parse_date(data.get('served_on'))
    evidence = str(data.get('evidence') or '').strip()
    if not 10<=len(evidence)<=1000:
        raise HTTPException(422,'Record how and when the notice was served, with an evidence reference.')
    async with db_transaction() as conn:
        row,_,_,due = await locked_case(conn,data.get('id'))
        if row['status']!='notice_queued' or due<=0:
            raise HTTPException(409,'The notice is not awaiting service or the instalment has been paid.')
        if served!=row['planned_service_on'] or served>today():
            raise HTTPException(422,'Record the planned service date once service is confirmed. Reissue the notice if that date was missed.')
        p=snapshot(row)
        deadline=working_deadline(served,{parse_date(d) for d in p['holidays']},
            parse_date(p['calendar_from']),parse_date(p['calendar_through']))
        await conn.execute('''UPDATE investment_payment_arrangements SET status='notice_served',
            served_on=$2,service_evidence=$3,rectify_by=$4,updated_at=now() WHERE id=$1''',
            row['id'],served,evidence,deadline)
        await audit(conn,actor,'service_recorded',row['id'],{'served_on':served,'deadline':deadline,'evidence':evidence})
    return {'status':'notice_served','rectify_by':str(deadline)}


async def prepare_agreement(data, actor):
    async with db_transaction() as conn:
        row,_,_,due=await locked_case(conn,data.get('id'))
        if row['status']!='notice_served' or not row['rectify_by'] or today()<=row['rectify_by'] or due<=0:
            raise HTTPException(409,'Wait until the full rectification period has elapsed and confirm an overdue balance.')
        if row['payment_proof_path'] or row['payment_proof_verified'] or row['communications_suspended_at']:
            raise HTTPException(409,'Resolve payment evidence or communication restrictions first.')
        if not row['email_verified'] or row['account_status']!='active' or row['email'].lower()!=row['account_email'].lower():
            raise HTTPException(409,'Confirm the investor’s verified contact before preparing an agreement.')
        p=snapshot(row)
        values={'name':row['full_name'],'subscription':row['subscription_id'],
            'reference':row['certificate_number'] or row['subscription_id'],
            'amount':f"{row['purchase_currency'] or 'LSL'} {due:,.2f}",'deadline':str(row['rectify_by']),'jurisdiction':p['jurisdiction']}
        text=render_template(p['agreement_template'],values)
        pdf=document_pdf('Share allocation withdrawal agreement',text,row['id'])
        key=f"investment-withdrawals/{row['id']}/agreement-{digest(pdf)}.pdf"
        await run_in_threadpool(runtime.storage.binary.put,key,pdf)
        await conn.execute('''UPDATE investment_payment_arrangements SET status='agreement_pending',
            agreement_storage_key=$2,agreement_sha256=$3,updated_at=now() WHERE id=$1''',row['id'],key,digest(pdf))
        url=get_frontend_path('/my-subscriptions')
        await enqueue_email(row['email'],row['full_name'],subject='Review your withdrawal agreement',
            body_html=render_email('Review your withdrawal agreement',
                f'<p>Hello {escape(row["full_name"])},</p><p>Your withdrawal agreement for subscription '
                f'{escape(row["subscription_id"])} is ready for review. Please review it before authorising your signature. '
                'If you dispute the record, contact admin@citizenbank.co.ls.</p>'
                f'<p>{button("Review agreement",url)}</p>'),
            recipient_id=row['investor_user_id'],created_by='investment_arrangements',conn=conn,
            dedupe_key='withdrawal-agreement:'+str(row['id']),communication_scope='investor')
        await audit(conn,actor,'agreement_prepared',row['id'],{'sha256':digest(pdf)})
    return {'status':'agreement_pending'}


async def investor_cases(user_id):
    async with db_connection() as conn:
        rows=await conn.fetch('''SELECT a.id,a.subscription_id,a.status,a.served_on,a.rectify_by,
            a.agreement_sha256,a.signed_at,
            a.agreed_total,s.total_amount,s.amount_paid,
            EXISTS(SELECT 1 FROM investment_account_restrictions x WHERE x.arrangement_id=a.id
              AND x.user_id=$1 AND x.status IN ('active','requested')) AS dormant
            FROM investment_payment_arrangements a JOIN share_subscriptions s USING(subscription_id)
            WHERE a.investor_user_id=$1 ORDER BY a.created_at DESC''',user_id)
        schedules=await conn.fetch('''SELECT i.arrangement_id,i.sequence,i.due_on,i.amount
            FROM investment_arrangement_instalments i JOIN investment_payment_arrangements a ON a.id=i.arrangement_id
            WHERE a.investor_user_id=$1 ORDER BY i.sequence''',user_id)
        return {'cases':[{**dict(r),
            'instalments':schedule_progress([i for i in schedules if i['arrangement_id']==r['id']],
                Decimal(r['total_amount'])-Decimal(r['amount_paid'] or 0),r['agreed_total'],today())} for r in rows]}


async def investor_case(conn, user_id, value):
    try:
        key=uuid.UUID(str(value))
    except (ValueError,TypeError):
        raise HTTPException(422,'Choose a valid arrangement.') from None
    row=await conn.fetchrow('''SELECT a.*,s.full_name FROM investment_payment_arrangements a
        JOIN share_subscriptions s USING(subscription_id) WHERE a.id=$1 AND a.investor_user_id=$2
        FOR UPDATE OF a''',key,user_id)
    if not row:
        raise HTTPException(404,'This arrangement is unavailable.')
    return row


async def read_document(user_id, key, kind):
    async with db_transaction() as conn:
        row=await investor_case(conn,user_id,key)
        columns={'notice':('notice_storage_key','notice_sha256'),
                 'agreement':('agreement_storage_key','agreement_sha256'),
                 'signed':('signed_storage_key','signed_sha256')}
        if kind not in columns:
            raise HTTPException(404,'Document unavailable.')
        storage,expected=columns[kind]
        if not row[storage] or not row[expected]:
            raise HTTPException(404,'Document unavailable.')
        try:
            content=await run_in_threadpool(runtime.storage.binary.get,row[storage])
        except FileNotFoundError:
            raise HTTPException(503,'Document storage is unavailable. Contact support.') from None
        if digest(content)!=row[expected]:
            raise HTTPException(503,'Document integrity check failed. Contact support.')
        return Response(content,media_type='application/pdf',headers={**PRIVATE,
            'Content-Disposition':f'inline; filename="withdrawal-{kind}.pdf"'})


async def admin_document(data):
    try:
        key=uuid.UUID(str(data.get('id')))
    except (ValueError,TypeError):
        raise HTTPException(422,'Choose a valid arrangement.') from None
    kind=data.get('kind')
    columns={'notice':('notice_storage_key','notice_sha256'),
             'agreement':('agreement_storage_key','agreement_sha256'),
             'signed':('signed_storage_key','signed_sha256')}
    if kind not in columns:
        raise HTTPException(404,'Document unavailable.')
    async with db_connection() as conn:
        row=await conn.fetchrow('SELECT * FROM investment_payment_arrangements WHERE id=$1',key)
    storage,expected=columns[kind]
    if not row or not row[storage] or not row[expected]:
        raise HTTPException(404,'Document unavailable.')
    try:
        content=await run_in_threadpool(runtime.storage.binary.get,row[storage])
    except FileNotFoundError:
        raise HTTPException(503,'Document storage is unavailable.') from None
    if digest(content)!=row[expected]:
        raise HTTPException(503,'Document integrity check failed.')
    return Response(content,media_type='application/pdf',headers=PRIVATE)


async def sign_agreement(user_id, data):
    if data.get('authorize') is not True:
        raise HTTPException(422,'Confirm your signature authorization for this document.')
    async with db_transaction() as conn:
        row=await investor_case(conn,user_id,data.get('id'))
        if row['status']!='agreement_pending' or data.get('sha256')!=row['agreement_sha256']:
            raise HTTPException(409,'The agreement changed or was already signed. Open the latest version.')
        _,_,_,due=await locked_case(conn,row['id'])
        current=await conn.fetchrow('''SELECT payment_proof_path,payment_proof_verified
            FROM share_subscriptions WHERE subscription_id=$1''',row['subscription_id'])
        if due<=0 or current['payment_proof_path'] or current['payment_proof_verified']:
            raise HTTPException(409,'Payment may have been made. Contact Citizen to reconcile the record before signing.')
        signature=await conn.fetchrow('''SELECT storage_key,image_sha256 FROM investor_signature_profiles
            WHERE user_id=$1''',user_id)
        if not signature:
            raise HTTPException(409,'Save your signature in your profile before signing.')
        original=await run_in_threadpool(runtime.storage.binary.get,row['agreement_storage_key'])
        image=await run_in_threadpool(runtime.storage.binary.get,signature['storage_key'])
        if digest(original)!=row['agreement_sha256'] or digest(image)!=signature['image_sha256']:
            raise HTTPException(503,'Document or signature integrity check failed.')
        now=datetime.now(timezone.utc)
        signed=await run_in_threadpool(signed_pdf,original,image,row['full_name'],now,row['agreement_sha256'])
        storage=f"investment-withdrawals/{row['id']}/signed-{digest(signed)}.pdf"
        await run_in_threadpool(runtime.storage.binary.put,storage,signed)
        await conn.execute('''UPDATE investment_payment_arrangements SET status='signed',signed_storage_key=$2,
            signed_sha256=$3,signed_at=$4,signature_sha256=$5,updated_at=now() WHERE id=$1''',
            row['id'],storage,digest(signed),now,signature['image_sha256'])
        await audit(conn,user_id,'agreement_signed',row['id'],{'original_sha256':row['agreement_sha256'],
            'signed_sha256':digest(signed),'signature_sha256':signature['image_sha256']})
    return {'status':'signed'}


async def finalize(data, actor):
    resolution=str(data.get('resolution_reference') or '').strip()
    if not 10<=len(resolution)<=1000 or data.get('register_reconciled') is not True:
        raise HTTPException(422,'Record the authorised resolution and confirm the share register was reconciled.')
    async with db_transaction() as conn:
        row,_,_,due=await locked_case(conn,data.get('id'))
        if row['status']!='signed' or not row['signed_sha256'] or not row['rectify_by'] or today()<=row['rectify_by'] or due<=0:
            raise HTTPException(409,'A signed agreement and an expired, unpaid notice are required.')
        if row['payment_proof_path'] or row['payment_proof_verified']:
            raise HTTPException(409,'Reconcile payment evidence before completing the withdrawal.')
        from app.libs.account_dormancy import restrict
        await restrict(conn,row,data,actor)
        # Register changes require the authorised resolution and separate reconciliation.
        # Keep all payments, certificates and historic holdings intact for audit.
        await conn.execute('''UPDATE investment_payment_arrangements SET status='withdrawn',
            resolution_reference=$2,withdrawn_at=now(),updated_at=now() WHERE id=$1''',row['id'],resolution)
        await conn.execute('''UPDATE share_subscriptions SET status='withdrawn',updated_at=now()
            WHERE subscription_id=$1''',row['subscription_id'])
        await audit(conn,actor,'withdrawal_finalized',row['id'],{'resolution_reference':resolution,
            'register_reconciled':True,'access_scope':'legally_reviewed_accounts'})
    return {'status':'withdrawn','message':'Withdrawal recorded. Reviewed accounts are dormant pending reactivation.'}


async def cancel_case(data,actor):
    reason=str(data.get('reason') or '').strip()
    if not 10<=len(reason)<=1000:
        raise HTTPException(422,'Record the reason for cancelling this process.')
    async with db_transaction() as conn:
        row,_,_,_=await locked_case(conn,data.get('id'))
        if row['status'] in TERMINAL or row['status']=='signed':
            raise HTTPException(409,'This process is already closed.')
        await conn.execute('''UPDATE investment_payment_arrangements SET status='cancelled',
            cancelled_reason=$2,updated_at=now() WHERE id=$1''',row['id'],reason)
        await audit(conn,actor,'cancelled',row['id'],{'reason':reason})
    return {'status':'cancelled'}


async def dormant(conn,user_id):
    from app.libs.account_dormancy import active_restrictions
    return await active_restrictions(conn,user_id)


async def admin_list():
    async with db_connection() as conn:
        p=await conn.fetchrow('SELECT * FROM investment_withdrawal_policy WHERE singleton=true')
        rows=await conn.fetch('''SELECT a.*,s.full_name,s.total_amount,s.amount_paid FROM investment_payment_arrangements a
            JOIN share_subscriptions s USING(subscription_id)
            ORDER BY a.created_at DESC LIMIT 500''')
        schedules=await conn.fetch('''SELECT arrangement_id,sequence,due_on,amount FROM investment_arrangement_instalments
            ORDER BY arrangement_id,sequence''')
        reviews=await conn.fetch('''SELECT r.id,r.arrangement_id,p.full_name,r.request_reason FROM investment_account_restrictions r
            JOIN user_profiles p ON p.user_id=r.user_id WHERE r.status='requested' ''')
    safe_rows=[]
    for row in rows:
        item={k:row[k] for k in ('id','subscription_id','full_name','status','served_on','rectify_by',
             'total_amount','amount_paid','resolution_reference','agreement_reference','created_by')}
        item['instalments']=schedule_progress([s for s in schedules if s['arrangement_id']==row['id']],
            Decimal(row['total_amount'])-Decimal(row['amount_paid'] or 0),row['agreed_total'],today())
        item['overdue_amount']=sum(i['remaining'] for i in item['instalments'] if i['state']=='overdue')
        item['account_reviews']=[dict(r) for r in reviews if r['arrangement_id']==row['id']]
        safe_rows.append(item)
    return {'policy':dict(p) if p else None,'arrangements':safe_rows}


async def admin_action(operation,data,actor):
    actor=getattr(actor,'sub',actor)
    if operation=='candidates':
        from app.libs.account_dormancy import candidates
        try: key=uuid.UUID(str(data.get('id')))
        except (ValueError,TypeError): raise HTTPException(422,'Choose a valid arrangement.') from None
        async with db_connection() as conn:
            return {'candidates':[dict(c) for c in await candidates(conn,key)]}
    if operation=='account-review':
        from app.libs.account_dormancy import review
        return await review(data,actor)
    handlers={'policy':save_policy,'create':create_arrangement,'notice':queue_notice,
        'service':record_service,'agreement':prepare_agreement,'finalize':finalize,'cancel':cancel_case}
    if operation=='list':
        return await admin_list()
    if operation=='preview':
        return await admin_document(data)
    if operation not in handlers:
        raise HTTPException(404,'Unknown payment arrangement action.')
    return await handlers[operation](data,actor)


async def reminder_eligible(conn, arrangement_id, sequence, number):
    row=await conn.fetchrow('''SELECT a.*,s.total_amount,s.amount_paid,s.status AS subscription_status,
        s.payment_proof_path,s.payment_proof_verified,s.email,s.full_name,s.purchase_currency,s.share_class,
        coalesce((SELECT r.reference FROM investor_subscription_references r WHERE r.subscription_id=s.subscription_id),
            s.certificate_number,s.source_reference,s.subscription_id) AS payment_reference,p.email AS account_email,
        p.email_verified,p.status AS account_status,i.communications_suspended_at
        FROM investment_payment_arrangements a JOIN share_subscriptions s USING(subscription_id)
        JOIN user_profiles p ON p.user_id=a.investor_user_id
        LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id WHERE a.id=$1''',arrangement_id)
    if not row or row['status']!='active' or row['subscription_status'] in ('completed','cancelled','withdrawn','rejected'):
        return None
    if row['payment_proof_path'] or row['payment_proof_verified'] or row['communications_suspended_at']:
        return None
    if not row['email_verified'] or row['account_status']!='active' or not row['email'] or row['email'].lower()!=str(row['account_email']).lower():
        return None
    schedule=await conn.fetch('''SELECT sequence,due_on,amount FROM investment_arrangement_instalments
        WHERE arrangement_id=$1 ORDER BY sequence''',arrangement_id)
    balance=max(Decimal(0),Decimal(row['total_amount'])-Decimal(row['amount_paid'] or 0))
    if Decimal(row['total_amount'])!=Decimal(row['subscription_total']) or balance>Decimal(row['agreed_total']):
        return None
    paid=max(Decimal(0),Decimal(row['agreed_total'])-balance)
    for item in schedule:
        remaining=Decimal(item['amount'])-min(paid,Decimal(item['amount']))
        paid=max(Decimal(0),paid-Decimal(item['amount']))
        if item['sequence']!=sequence:
            continue
        if remaining<=0 or number not in (1,2,3):
            return None
        key=f'arrangement-reminder:{arrangement_id}:{sequence}:1'
        if number==1 and today()!=item['due_on']-timedelta(days=1):
            return None
        if number==3 and today()!=item['due_on']:
            return None
        if number==2:
            sent=await conn.fetchval("SELECT sent_at FROM email_queue WHERE dedupe_key=$1 AND status='sent'",key)
            if not sent or today()<item['due_on']+timedelta(days=7):
                return None
        return row,item,remaining
    return None


async def process_arrangement_reminders():
    queued=0
    async with db_connection() as conn:
        rows=await conn.fetch('''SELECT a.id,i.sequence FROM investment_payment_arrangements a
            JOIN investment_arrangement_instalments i ON i.arrangement_id=a.id
            WHERE a.status='active' AND i.due_on<=$1 ORDER BY i.due_on LIMIT 500''',today()+timedelta(days=3))
        for entry in rows:
            async with conn.transaction():
                # One notice the day before, one on the agreed date, then the
                # existing seven-day overdue follow-up if the balance remains.
                for number in (1,3,2):
                    key=f"arrangement-reminder:{entry['id']}:{entry['sequence']}:{number}"
                    if await conn.fetchval('SELECT 1 FROM email_queue WHERE dedupe_key=$1',key):
                        continue
                    eligible=await reminder_eligible(conn,entry['id'],entry['sequence'],number)
                    if not eligible:
                        continue
                    row,instalment,remaining=eligible
                    currency=row['purchase_currency'] or ('ZAR' if row['share_class']=='Class B' else 'LSL')
                    if number==1:
                        title='Reminder: your arranged share payment is tomorrow'
                        opening='The payment date you saved is tomorrow'
                    elif number==3:
                        title='Your arranged share payment is due today'
                        opening='The payment date you saved is today'
                    else:
                        title='Follow-up on your arranged share payment'
                        opening='The payment date you saved has passed'
                    html=render_email(title,
                        f'<p>Hello {escape(row["full_name"])},</p><p>{opening}. It covers an instalment of '
                        f'{escape(str(currency))} {remaining:,.2f}, due on {instalment["due_on"]} for subscription '
                        f'{escape(row["subscription_id"])}. Use CB reference {escape(row["payment_reference"] or row["subscription_id"])}. '
                        'If you have already paid, please upload proof so we can match it.</p>'
                        f'<p>{button("View payment options",get_frontend_path("/my-subscriptions?subscription="+quote(row["subscription_id"],safe="")+"&action=pay"))}</p>'
                        '<p>Contact admin@citizenbank.co.ls if you need help or wish to discuss the arrangement.</p>')
                    await enqueue_email(row['email'],row['full_name'],subject=title,
                        body_html=html,recipient_id=row['investor_user_id'],created_by='investment_arrangements',
                        conn=conn,dedupe_key=key,communication_scope='investor')
                    queued+=1
    return {'queued':queued}
