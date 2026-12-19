"""Scheduled share-payment reminders for selected, new and arranged payments."""
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

from app.libs.database import db_connection
from app.libs.email_brand import button, render_email
from app.libs.email_queue import enqueue_email
from app.libs.url_helpers import get_frontend_path
PREFIX = 'share-payment-reminder:'
DAILY_PREFIX = 'share-payment-reminder-daily:'
LOCAL = timezone(timedelta(hours=2))
# Existing investors keep the administrator-selected two-reminder sequence.
# New subscriptions from this release receive up to five morning reminders.
DAILY_ROLLOUT_AT = datetime(2026, 12, 19, 0, 0, tzinfo=LOCAL)
LEGACY_PILOT_LIMIT = 3
LEGACY_PILOT_SOURCE = 'system:recent-investor-reminder-pilot'
LEGACY_AUTO_SOURCE = 'system:subscription-confirmation'


def reminder_body(name, subscription_id, reference, amount_due, reminder_number, currency='ZAR', daily=False):
    title = 'A gentle reminder about your share subscription'
    url = get_frontend_path('/my-subscriptions?subscription=' + quote(subscription_id, safe='') + '&action=pay')
    if reminder_number == 1:
        opening = 'This is a friendly reminder that your share subscription still has an outstanding balance.'
    else:
        opening = 'A quick follow-up: our records still show an outstanding balance for this share subscription.'
    content = f"""<p>Hi {escape(name)},</p>
    <p>{opening} If you have already paid, please upload your proof of payment in your investment portfolio so our team can match it.</p>
    <p><strong>Subscription:</strong> {escape(subscription_id)}<br><strong>CB payment reference:</strong> {escape(reference)}<br><strong>Outstanding amount:</strong> {escape(currency)} {amount_due:,.2f}</p>
    <p>Open the payment page to choose South Africa or Lesotho and view the matching receiving account. The page will show your payment reference and current balance with the account details.</p>
    <p>{button('View payment options', url)}</p>
    <p>{'For a newly submitted subscription, reminders are sent once each morning for up to five days while a balance remains. You can record a payment date from the payment page.' if daily else 'We will send no more than two reminders in this selected sequence.'} If you do not wish to proceed, please contact admin@citizenbank.co.ls.</p>"""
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
          AND s.created_at < $5::timestamptz
          AND (($4=1 AND s.created_at<=now()-interval '24 hours')
            OR ($4=2 AND r.last_sent_at<=now()-interval '7 days')))""",
        subscription_id, cycle, reminder_number-1, reminder_number, DAILY_ROLLOUT_AT)


async def still_eligible_daily(conn, subscription_id, reminder_day):
    if reminder_day not in range(1, 6):
        return False
    return await conn.fetchval(f"""SELECT EXISTS(SELECT 1 FROM share_subscriptions s
        LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id
            OR (s.investor_person_id IS NULL AND i.provider_subject=s.user_id)
        JOIN user_profiles p ON p.user_id=coalesce(s.user_id,i.provider_subject)
        WHERE s.subscription_id=$1 AND {ELIGIBLE}
          AND s.created_at >= $3::timestamptz
          AND (now() AT TIME ZONE 'Africa/Maseru')::date -
              (s.created_at AT TIME ZONE 'Africa/Maseru')::date = $2
          AND EXTRACT(HOUR FROM now() AT TIME ZONE 'Africa/Maseru') BETWEEN 6 AND 7)""",
        subscription_id, reminder_day, DAILY_ROLLOUT_AT)


async def enable_subscription_reminders(conn):
    """Start a fixed three-subscriber legacy pilot; other legacy reminders stay admin-selected."""
    await conn.execute('''UPDATE subscription_payment_reminder_controls
        SET enabled=false,updated_at=now()
        WHERE enabled=true AND enabled_by=$1''', LEGACY_AUTO_SOURCE)
    selected=await conn.fetchval('''SELECT count(*) FROM subscription_payment_reminder_controls
        WHERE enabled_by=$1''', LEGACY_PILOT_SOURCE)
    remaining=max(0,LEGACY_PILOT_LIMIT-int(selected or 0))
    if not remaining:
        return 0
    candidates=await conn.fetch(f"""SELECT s.subscription_id
        FROM share_subscriptions s
        LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id
            OR (s.investor_person_id IS NULL AND i.provider_subject=s.user_id)
        LEFT JOIN subscription_payment_reminder_controls c ON c.subscription_id=s.subscription_id
        JOIN user_profiles p ON p.user_id=coalesce(s.user_id,i.provider_subject)
        WHERE {ELIGIBLE} AND s.created_at < $1::timestamptz
          AND ({INVITED} OR {CONFIRMED})
          AND coalesce(c.sent_count,0)<2
          AND (c.subscription_id IS NULL OR c.enabled_by=$2)
          AND NOT EXISTS(SELECT 1 FROM subscription_payment_reminder_controls pilot
              WHERE pilot.subscription_id=s.subscription_id AND pilot.enabled_by=$3)
        ORDER BY s.created_at DESC,s.subscription_id DESC LIMIT $4""",
        DAILY_ROLLOUT_AT, LEGACY_AUTO_SOURCE, LEGACY_PILOT_SOURCE, remaining)
    enrolled=0
    for row in candidates:
        await conn.execute('''INSERT INTO subscription_payment_reminder_controls
            (subscription_id,enabled,enabled_by,enabled_at)
            VALUES($1,true,$2,now())
            ON CONFLICT(subscription_id) DO UPDATE SET enabled=true,enabled_by=EXCLUDED.enabled_by,
                enabled_at=now(),updated_at=now()
            WHERE subscription_payment_reminder_controls.enabled_by=$3''',
            row['subscription_id'], LEGACY_PILOT_SOURCE, LEGACY_AUTO_SOURCE)
        enrolled+=1
    return enrolled


async def process_unpaid_reminders():
    queued = 0
    async with db_connection() as conn:
        enrolled=await enable_subscription_reminders(conn)
        pilot_active=await conn.fetchval('''SELECT count(*) FROM subscription_payment_reminder_controls
            WHERE enabled=true AND enabled_by=$1''', LEGACY_PILOT_SOURCE)
        pilot_candidates=await conn.fetchval(f"""SELECT count(*) FROM share_subscriptions s
            LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id
                OR (s.investor_person_id IS NULL AND i.provider_subject=s.user_id)
            LEFT JOIN subscription_payment_reminder_controls c ON c.subscription_id=s.subscription_id
            JOIN user_profiles p ON p.user_id=coalesce(s.user_id,i.provider_subject)
            WHERE {ELIGIBLE} AND s.created_at < $1::timestamptz AND ({INVITED} OR {CONFIRMED})
              AND coalesce(c.sent_count,0)<2 AND (c.subscription_id IS NULL OR c.enabled_by=$2)""",
            DAILY_ROLLOUT_AT, LEGACY_AUTO_SOURCE)
        raw_open=await conn.fetchval('''SELECT count(*) FROM share_subscriptions s
            WHERE s.created_at < $1::timestamptz AND coalesce(s.total_amount,0)>coalesce(s.amount_paid,0)
              AND s.status NOT IN ('cancelled','completed','rejected','withdrawn')
              AND coalesce(s.payment_status,'') IN ('unpaid','partial','pending','pending_payment')
              AND nullif(s.payment_proof_path,'') IS NULL AND coalesce(s.payment_proof_verified,false)=false
              AND NOT EXISTS(SELECT 1 FROM investment_payment_arrangements a
                WHERE a.subscription_id=s.subscription_id AND a.status<>'cancelled')''',DAILY_ROLLOUT_AT)
        invited_open=await conn.fetchval(f"""SELECT count(*) FROM share_subscriptions s
            WHERE s.created_at < $1::timestamptz AND coalesce(s.total_amount,0)>coalesce(s.amount_paid,0)
              AND s.status NOT IN ('cancelled','completed','rejected','withdrawn')
              AND coalesce(s.payment_status,'') IN ('unpaid','partial','pending','pending_payment')
              AND nullif(s.payment_proof_path,'') IS NULL AND coalesce(s.payment_proof_verified,false)=false
              AND NOT EXISTS(SELECT 1 FROM investment_payment_arrangements a
                WHERE a.subscription_id=s.subscription_id AND a.status<>'cancelled')
              AND ({INVITED} OR {CONFIRMED})""",DAILY_ROLLOUT_AT)
        print('Investor reminder pilot status:', {'newly_enrolled':int(enrolled or 0),
            'active_controls':int(pilot_active or 0),'open_legacy_subscriptions':int(raw_open or 0),
            'invited_or_confirmed_open_subscriptions':int(invited_open or 0),
            'eligible_legacy_subscriptions':int(pilot_candidates or 0)})
        local_now = datetime.now(LOCAL)
        if 6 <= local_now.hour < 8:
            recent = await conn.fetch(f"""SELECT s.subscription_id,
                coalesce(s.user_id,i.provider_subject) AS user_id,s.full_name,s.email,
                greatest(coalesce(s.total_amount,0)-coalesce(s.amount_paid,0),0) AS amount_due,
                coalesce((SELECT r.reference FROM investor_subscription_references r WHERE r.subscription_id=s.subscription_id),
                    s.certificate_number,s.source_reference,s.subscription_id) AS reference,
                coalesce(s.purchase_currency,CASE WHEN coalesce(s.share_class,'Class B')='Class B' THEN 'ZAR' ELSE 'LSL' END) AS currency,
                (now() AT TIME ZONE 'Africa/Maseru')::date -
                    (s.created_at AT TIME ZONE 'Africa/Maseru')::date AS reminder_day
                FROM share_subscriptions s
                LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id
                    OR (s.investor_person_id IS NULL AND i.provider_subject=s.user_id)
                JOIN user_profiles p ON p.user_id=coalesce(s.user_id,i.provider_subject)
                WHERE {ELIGIBLE} AND s.created_at >= $1::timestamptz
                  AND (now() AT TIME ZONE 'Africa/Maseru')::date -
                      (s.created_at AT TIME ZONE 'Africa/Maseru')::date BETWEEN 1 AND 5
                  AND NOT EXISTS(SELECT 1 FROM email_queue q WHERE q.dedupe_key=
                    $2||s.subscription_id||':'||((now() AT TIME ZONE 'Africa/Maseru')::date-
                    (s.created_at AT TIME ZONE 'Africa/Maseru')::date)::text)
                ORDER BY s.created_at LIMIT 100""", DAILY_ROLLOUT_AT, DAILY_PREFIX)
            for row in recent:
                day = int(row['reminder_day'])
                if not await still_eligible_daily(conn,row['subscription_id'],day):
                    continue
                async with conn.transaction():
                    title,body=reminder_body(row['full_name'],row['subscription_id'],
                        row['reference'] or row['subscription_id'],float(row['amount_due']),day,row['currency'],daily=True)
                    result=await enqueue_email(row['email'],row['full_name'],subject=title,body_html=body,
                        recipient_id=row['user_id'],created_by='subscription_reminders',conn=conn,
                        dedupe_key=f"{DAILY_PREFIX}{row['subscription_id']}:{day}",communication_scope='investor')
                    queued += 1 if result.get('queue_id') else 0
        rows = await conn.fetch(f"""SELECT s.subscription_id,coalesce(s.user_id,i.provider_subject) AS user_id,s.full_name,s.email,
            greatest(coalesce(s.total_amount,0)-coalesce(s.amount_paid,0),0) AS amount_due,
            coalesce((SELECT r.reference FROM investor_subscription_references r WHERE r.subscription_id=s.subscription_id),
                s.certificate_number,s.source_reference,s.subscription_id) AS reference,
            coalesce(s.purchase_currency,CASE WHEN coalesce(s.share_class,'Class B')='Class B' THEN 'ZAR' ELSE 'LSL' END) AS currency,
            c.cycle,c.sent_count,
            CASE WHEN c.sent_count=0 THEN 1 ELSE 2 END AS reminder_number
            FROM share_subscriptions s
            JOIN subscription_payment_reminder_controls c ON c.subscription_id=s.subscription_id
            LEFT JOIN investor_profiles i ON i.person_id=s.investor_person_id
                OR (s.investor_person_id IS NULL AND i.provider_subject=s.user_id)
            JOIN user_profiles p ON p.user_id=coalesce(s.user_id,i.provider_subject)
            WHERE {ELIGIBLE} AND s.created_at < $2::timestamptz AND c.enabled=true AND c.sent_count<2
              AND ((c.sent_count=0 AND s.created_at<=now()-interval '24 hours')
                OR (c.sent_count=1 AND c.last_sent_at<=now()-interval '7 days'))
              AND NOT EXISTS(SELECT 1 FROM email_queue q WHERE q.dedupe_key=
                $1||s.subscription_id||':'||c.cycle::text||':'||(c.sent_count+1)::text
                AND q.status IN ('pending','processing','retrying','sent'))
            ORDER BY coalesce(c.last_sent_at,s.created_at),s.created_at LIMIT 50""", PREFIX, DAILY_ROLLOUT_AT)
        for row in rows:
            async with conn.transaction():
                title, body = reminder_body(row['full_name'], row['subscription_id'],
                    row['reference'] or row['subscription_id'],
                    float(row['amount_due']), int(row['reminder_number']),row['currency'])
                key=f"{PREFIX}{row['subscription_id']}:{row['cycle']}:{row['reminder_number']}"
                result=await enqueue_email(row['email'],row['full_name'],subject=title,body_html=body,
                    recipient_id=row['user_id'],created_by='subscription_reminders',conn=conn,
                    dedupe_key=key,communication_scope='investor')
                queued += 1 if result.get('queue_id') else 0
    return {'queued': queued}
