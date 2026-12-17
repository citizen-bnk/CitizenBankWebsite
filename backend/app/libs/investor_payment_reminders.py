"""Opt-in, at-most-two payment reminders per selected subscription."""
from html import escape
from urllib.parse import quote

from app.libs.database import db_connection
from app.libs.email_brand import button, render_email
from app.libs.email_queue import enqueue_email
from app.libs.url_helpers import get_frontend_path
from app.libs.investor_safe_documents import TEMPLATE_FILE, SHA

SAFE_SHA = '8d4e40587da58e5d3b13e4d93c610a9ae297060fa77021684ab67e5822299cf2'
PREFIX = 'share-payment-reminder:'


def reminder_body(name, subscription_id, reference, amount_due, reminder_number):
    if SHA(TEMPLATE_FILE.read_bytes().replace(b"\r\n", b"\n")) != SAFE_SHA:
        raise RuntimeError('Approved SAFE payment instructions need review.')
    title = 'A gentle reminder about your share subscription'
    url = get_frontend_path('/my-subscriptions?subscription=' + quote(subscription_id, safe=''))
    if reminder_number == 1:
        opening = 'This is a friendly reminder that your share subscription still has an outstanding balance.'
    else:
        opening = 'A quick follow-up: our records still show an outstanding balance for this share subscription.'
    content = f"""<p>Hi {escape(name)},</p>
    <p>{opening} If you have already paid, please upload your proof of payment in your investment portfolio so our team can match it.</p>
    <p><strong>Subscription:</strong> {escape(subscription_id)}<br><strong>Outstanding amount:</strong> ZAR {amount_due:,.2f}</p>
    <h2>South Africa bank transfer</h2>
    <p><strong>Bank:</strong> First National Bank South Africa<br>
    <strong>Account name:</strong> Citizen Pay (Pty) Ltd<br>
    <strong>Account number:</strong> 63187396221<br>
    <strong>Branch code:</strong> 250655<br>
    <strong>Payment reference:</strong> {escape(reference)}</p>
    <p>This account is held by Citizen Pay (Pty) Ltd. Payments are allocated to your Citizen Digital Ltd subscription. Please use the exact reference and retain your bank confirmation. Instalments are permitted under the SAFE terms.</p>
    <p>{button('View subscription or upload proof', url)}</p>
    <p>We will send no more than two reminders in this sequence. If you do not wish to proceed, please contact admin@citizenbank.co.ls.</p>"""
    return title, render_email(title, content)


INVITED = """EXISTS(SELECT 1 FROM invitations v WHERE v.role='investor'
    AND v.status IN ('pending','sent','accepted')
    AND (v.id=s.invitation_id OR lower(trim(v.email))=lower(trim(s.email))))"""

CONFIRMED = """EXISTS(SELECT 1 FROM email_queue q
    WHERE q.dedupe_key='subscription:'||s.subscription_id||':created'
      AND q.status='sent' AND lower(trim(q.recipient_email))=lower(trim(s.email)))"""

ELIGIBLE = f"""(s.created_at >= now()-interval '90 days' OR {INVITED} OR {CONFIRMED})
    AND NOT EXISTS(SELECT 1 FROM investment_payment_arrangements a WHERE a.subscription_id=s.subscription_id AND a.status<>'cancelled')
    AND coalesce(s.total_amount,0)>coalesce(s.amount_paid,0)
    AND s.status NOT IN ('cancelled','completed','rejected','withdrawn')
    AND coalesce(s.payment_status,'') IN ('unpaid','partial','pending','pending_payment')
    AND nullif(s.payment_proof_path,'') IS NULL
    AND coalesce(s.payment_proof_verified,false)=false
    AND p.status='active' AND p.email_verified=true
    AND lower(trim(p.email))=lower(trim(s.email))
    AND lower(s.email) NOT LIKE '%.test'
    AND coalesce(i.communications_suspended_at IS NULL,true)
    AND NOT EXISTS(SELECT 1 FROM investor_engagement_state e
        WHERE e.email=lower(trim(s.email)) AND e.paused_until>now())"""


async def still_eligible(conn, subscription_id, cycle, reminder_number):
    return await conn.fetchval(f"""SELECT EXISTS(SELECT 1 FROM share_subscriptions s
        LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id
            OR (s.investor_person_id IS NULL AND i.provider_subject=s.user_id)
        JOIN user_profiles p ON p.user_id=coalesce(s.user_id,i.provider_subject)
        JOIN subscription_payment_reminder_controls r ON r.subscription_id=s.subscription_id
        WHERE s.subscription_id=$1 AND {ELIGIBLE}
          AND r.enabled=true AND r.cycle=$2 AND r.sent_count=$3 AND r.sent_count<2
          AND (($4=1 AND s.created_at<=now()-interval '24 hours')
            OR ($4=2 AND r.last_sent_at<=now()-interval '7 days')))""",
        subscription_id, cycle, reminder_number-1, reminder_number)


async def enable_subscription_reminders(conn):
    """Enroll invited or confirmed subscribers once, preserving admin choices."""
    await conn.execute(f"""INSERT INTO subscription_payment_reminder_controls
        (subscription_id,enabled,enabled_by,enabled_at)
        SELECT s.subscription_id,true,'system:subscription-confirmation',now()
        FROM share_subscriptions s
        LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id
            OR (s.investor_person_id IS NULL AND i.provider_subject=s.user_id)
        JOIN user_profiles p ON p.user_id=coalesce(s.user_id,i.provider_subject)
        WHERE {ELIGIBLE}
          AND ({INVITED} OR {CONFIRMED})
        ON CONFLICT(subscription_id) DO NOTHING""")


async def process_unpaid_reminders():
    queued = 0
    async with db_connection() as conn:
        await enable_subscription_reminders(conn)
        rows = await conn.fetch(f"""SELECT s.subscription_id,coalesce(s.user_id,i.provider_subject) AS user_id,s.full_name,s.email,
            greatest(coalesce(s.total_amount,0)-coalesce(s.amount_paid,0),0) AS amount_due,
            coalesce(s.source_reference,s.certificate_number,s.subscription_id) AS reference,
            c.cycle,c.sent_count,
            CASE WHEN c.sent_count=0 THEN 1 ELSE 2 END AS reminder_number
            FROM share_subscriptions s
            JOIN subscription_payment_reminder_controls c ON c.subscription_id=s.subscription_id
            LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id
                OR (s.investor_person_id IS NULL AND i.provider_subject=s.user_id)
            JOIN user_profiles p ON p.user_id=coalesce(s.user_id,i.provider_subject)
            WHERE {ELIGIBLE} AND c.enabled=true AND c.sent_count<2
              AND ((c.sent_count=0 AND s.created_at<=now()-interval '24 hours')
                OR (c.sent_count=1 AND c.last_sent_at<=now()-interval '7 days'))
              AND NOT EXISTS(SELECT 1 FROM email_queue q WHERE q.dedupe_key=
                $1||s.subscription_id||':'||c.cycle::text||':'||(c.sent_count+1)::text
                AND q.status IN ('pending','processing','retrying','sent'))
            ORDER BY coalesce(c.last_sent_at,s.created_at),s.created_at LIMIT 50""", PREFIX)
        for row in rows:
            async with conn.transaction():
                title, body = reminder_body(row['full_name'], row['subscription_id'],
                    row['reference'] or row['subscription_id'],
                    float(row['amount_due']), int(row['reminder_number']))
                key=f"{PREFIX}{row['subscription_id']}:{row['cycle']}:{row['reminder_number']}"
                result=await enqueue_email(row['email'],row['full_name'],subject=title,body_html=body,
                    recipient_id=row['user_id'],created_by='subscription_reminders',conn=conn,
                    dedupe_key=key,communication_scope='investor')
                queued += 1 if result.get('queue_id') else 0
    return {'queued': queued}
