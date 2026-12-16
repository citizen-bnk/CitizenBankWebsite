"""Three gentle investor reminders, one sequence per contact address."""
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

from app.libs.database import db_connection
from app.libs.email_brand import button, render_email
from app.libs.email_queue import enqueue_email

BASE = 'https://citizenbank.co.ls'
MAX_MESSAGES = 3
FOLLOW_UP_DAYS = (10, 30)


async def _sync(conn):
    """Refresh the next action without restarting a contact's message count."""
    invitations = await conn.fetch("""WITH latest AS (
        SELECT DISTINCT ON (lower(trim(email))) * FROM invitations
        WHERE role='investor' AND status IN ('pending','sent','accepted')
          AND email IS NOT NULL AND trim(email)<>''
        ORDER BY lower(trim(email)),created_at DESC LIMIT 500
    ) SELECT
        i.id,lower(trim(i.email)) AS email,i.full_name,i.token,i.status,
        coalesce(i.sent_at,delivery.sent_at) AS sent_at,i.accepted_at,i.expires_at
        FROM latest i JOIN LATERAL (
            SELECT q.sent_at FROM email_queue q WHERE lower(q.recipient_email)=lower(i.email)
              AND q.status='sent' AND q.body_html LIKE '%'||i.token||'%'
            ORDER BY q.sent_at DESC LIMIT 1
        ) delivery ON true""")
    for invite in invitations:
        if invite['status'] in ('pending','sent'):
            if not invite['sent_at']:
                continue
            phase='invitation'
            start=invite['sent_at'] or datetime.now(timezone.utc)
        else:
            phase='setup'
            start=invite['accepted_at'] or datetime.now(timezone.utc)
        due=max(start+timedelta(days=3),datetime.now(timezone.utc)+timedelta(days=1))
        await conn.execute("""INSERT INTO investor_engagement_state(email,invitation_id,phase,next_due_at)
            VALUES($1,$2,$3,$4) ON CONFLICT(email) DO UPDATE SET
            invitation_id=EXCLUDED.invitation_id,phase=EXCLUDED.phase,
            next_due_at=CASE WHEN investor_engagement_state.phase<>EXCLUDED.phase
                THEN now()+interval '3 days' ELSE investor_engagement_state.next_due_at END,
            updated_at=now()
            WHERE investor_engagement_state.stopped_at IS NULL""",
            invite['email'],invite['id'],phase,due)

    profiles = await conn.fetch("""SELECT lower(trim(p.email)) AS email,max(p.user_id) AS user_id,
        count(*) AS profile_count FROM user_profiles p
        WHERE p.status='active' AND p.email IS NOT NULL AND trim(p.email)<>''
        AND EXISTS(SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id
            WHERE ur.user_id=p.user_id AND r.role_name IN ('investor','shareholder'))
        GROUP BY lower(trim(p.email)) HAVING count(*)=1 LIMIT 500""")
    for profile in profiles:
        await conn.execute("""INSERT INTO investor_engagement_state(email,user_id,phase,next_due_at)
            VALUES($1,$2,'profile',now()+interval '3 days')
            ON CONFLICT(email) DO UPDATE SET user_id=EXCLUDED.user_id,phase='profile',
            next_due_at=CASE WHEN investor_engagement_state.phase<>'profile'
                THEN now()+interval '3 days' ELSE investor_engagement_state.next_due_at END,
            updated_at=now()
            WHERE investor_engagement_state.stopped_at IS NULL""",
            profile['email'],profile['user_id'])


async def _profile_missing(conn,user_id):
    from app.libs.profile_progress import profile_progress
    from app.apis.user_management import get_profile_stages
    profile = await conn.fetchrow('SELECT * FROM user_profiles WHERE user_id=$1 AND status=$2',user_id,'active')
    if not profile:return []
    stages,subscribed = await get_profile_stages(conn,user_id)
    roles = [r['role_name'] for r in await conn.fetch("""SELECT r.role_name FROM user_roles ur
        JOIN roles r ON r.id=ur.role_id WHERE ur.user_id=$1""",user_id)]
    progress = profile_progress(dict(profile),stages,roles,subscribed)
    return [field for fields in progress['profile_missing_by_stage'].values() for field in fields]


def _content(phase,name,invite,missing,email):
    first=escape((name or 'Citizen investor').split(' ')[0])
    if phase=='invitation':
        expired=bool(invite['expires_at'] and invite['expires_at']<=datetime.now(timezone.utc))
        url=(BASE+'/auth/forgot-password?email='+quote(email)) if expired else (BASE+'/invite-acceptance?token='+quote(str(invite['token'])))
        text=f'<p>Hi {first}, your private invitation to explore Citizen Digital is ready when you are.</p><p>Review it at a time that suits you. No investment decision is made by opening the invitation.</p>'
        action=button('Request a fresh invitation' if expired else 'Review invitation',url)
        title='Your Citizen invitation'
    elif phase=='setup':
        url=BASE+'/auth/forgot-password?email='+quote(email)
        text=f'<p>Hi {first}, your invitation has been accepted. You can set up access to your Citizen account whenever you are ready.</p>'
        action=button('Set up account access',url)
        title='Your Citizen account is ready'
    else:
        url=BASE+'/profile'
        field=escape((missing[0] if missing else 'profile detail').replace('_',' '))
        text=f'<p>Hi {first}, one small update will help us keep your investor profile ready: <strong>{field}</strong>.</p><p>You can add it at your own pace. Your existing investment record stays available.</p>'
        action=button('Update my profile',url)
        title='A quick profile update'
    recovery=BASE+'/auth/forgot-password?email='+quote(email)
    return title,render_email(title,text+f'<p>{action}</p><p style="font-size:13px">Need a new password? <a href="{escape(recovery,quote=True)}">Recover account access</a>. This is one of at most three spaced reminders. You can pause profile emails in your account preferences.</p>')


async def process_engagement():
    stats={'queued':0,'skipped':0,'stopped':0}
    async with db_connection() as conn:
        await _sync(conn)
        due=await conn.fetch("""SELECT email FROM investor_engagement_state WHERE stopped_at IS NULL
            AND (paused_until IS NULL OR paused_until<=now()) AND next_due_at<=now()
            AND message_count<3 ORDER BY next_due_at LIMIT 10""")
        for item in due:
            async with conn.transaction():
                state=await conn.fetchrow("""SELECT * FROM investor_engagement_state
                    WHERE email=$1 FOR UPDATE""",item['email'])
                if not state or state['stopped_at'] or state['next_due_at']>datetime.now(timezone.utc):
                    continue
                if state['phase'] in ('invitation','setup'):
                    subscribed=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM share_subscriptions s
                        WHERE (s.invitation_id=$1 OR lower(trim(s.email))=$2)
                        AND coalesce(s.status,'') NOT IN ('cancelled','rejected','withdrawn'))''',
                        state['invitation_id'],state['email'])
                    if subscribed:
                        await conn.execute('''UPDATE investor_engagement_state SET stopped_at=now(),
                            stop_reason='subscription_created',updated_at=now() WHERE email=$1''',state['email'])
                        stats['stopped']+=1
                        continue
                if state['phase']=='profile':
                    payment_reminders=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM share_subscriptions s
                        JOIN subscription_payment_reminder_controls c ON c.subscription_id=s.subscription_id
                        WHERE c.enabled AND c.sent_count<2 AND (s.user_id=$1 OR lower(trim(s.email))=$2)
                        AND coalesce(s.total_amount,0)>coalesce(s.amount_paid,0)
                        AND coalesce(s.status,'') NOT IN ('cancelled','completed','rejected','withdrawn'))''',
                        state['user_id'],state['email'])
                    if payment_reminders:
                        await conn.execute('''UPDATE investor_engagement_state SET next_due_at=now()+interval '3 days',
                            updated_at=now() WHERE email=$1''',state['email'])
                        stats['skipped']+=1
                        continue
                invite=None
                if state['phase'] in ('invitation','setup'):
                    invite=await conn.fetchrow('''SELECT i.*,
                        coalesce(i.sent_at,delivery.sent_at) AS verified_sent_at
                        FROM invitations i LEFT JOIN LATERAL (
                          SELECT q.sent_at FROM email_queue q WHERE lower(q.recipient_email)=lower(i.email)
                            AND q.status='sent' AND q.body_html LIKE '%'||i.token||'%'
                          ORDER BY q.sent_at DESC LIMIT 1
                        ) delivery ON true WHERE i.id=$1''',state['invitation_id'])
                    if not invite or (state['phase']=='invitation' and
                        (invite['status'] not in ('pending','sent') or not invite['verified_sent_at'])) or (
                        state['phase']=='setup' and invite['status']!='accepted'):
                        await conn.execute("""UPDATE investor_engagement_state SET stopped_at=now(),
                            stop_reason='invitation_changed' WHERE email=$1""",state['email'])
                        stats['stopped']+=1
                        continue
                missing=[]
                if state['phase']=='profile':
                    missing=await _profile_missing(conn,state['user_id'])
                    pref=await conn.fetchval('SELECT channel_email FROM notification_preferences WHERE user_id=$1',state['user_id'])
                    if not missing or pref is False:
                        await conn.execute("""UPDATE investor_engagement_state SET stopped_at=now(),
                            stop_reason=$2 WHERE email=$1""",state['email'],'profile_complete' if not missing else 'email_disabled')
                        stats['stopped']+=1
                        continue
                name=(invite['full_name'] if invite else await conn.fetchval(
                    'SELECT full_name FROM user_profiles WHERE user_id=$1',state['user_id'])) or 'Citizen investor'
                title,body=_content(state['phase'],name,invite,missing,state['email'])
                count=state['message_count']+1
                await enqueue_email(recipient_email=state['email'],recipient_name=name,
                    recipient_id=state['user_id'],subject=title,body_html=body,
                    created_by='investor_engagement',conn=conn,
                    dedupe_key=f"investor-engagement:{state['email']}:{count}",communication_scope='investor')
                if count>=MAX_MESSAGES:
                    await conn.execute("""UPDATE investor_engagement_state SET message_count=$2,
                        last_queued_at=now(),stopped_at=now(),stop_reason='sequence_complete',
                        updated_at=now() WHERE email=$1""",state['email'],count)
                else:
                    await conn.execute("""UPDATE investor_engagement_state SET message_count=$2,
            last_queued_at=now(),next_due_at=now()+($3::integer * interval '1 day'),
                        updated_at=now() WHERE email=$1""",state['email'],count,FOLLOW_UP_DAYS[count-1])
                stats['queued']+=1
    return stats


async def pause_emails(user_id,days):
    if days not in (30,36500):
        raise ValueError('Choose a 30-day pause or stop.')
    async with db_connection() as conn:
        email=await conn.fetchval('SELECT lower(trim(email)) FROM user_profiles WHERE user_id=$1',user_id)
        if email:
            eligible=await conn.fetchval('''SELECT EXISTS(
                SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id
                WHERE ur.user_id=$1 AND r.role_name IN ('investor','shareholder'))''',user_id)
            if not eligible:
                raise ValueError('Investor reminders are available to investor profiles only.')
            await conn.execute("""INSERT INTO investor_engagement_state
                (email,user_id,phase,next_due_at,paused_until)
                VALUES($1,$2,'profile',now()+interval '3 days',now()+($3::integer * interval '1 day'))
                ON CONFLICT(email) DO UPDATE SET paused_until=EXCLUDED.paused_until,
                updated_at=now()""",email,user_id,days)
    return {'paused':True,'days':days}
