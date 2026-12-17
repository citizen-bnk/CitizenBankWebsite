"""Investor reminder preferences, communication suspension and delegated share administration."""
import json
import uuid

from fastapi import HTTPException

from app.libs.database import db_connection, db_transaction


def _person_id(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, 'Choose a valid investor record.') from None


async def reminder_list(person_id, can_restart=False):
    person = _person_id(person_id)
    async with db_connection() as conn:
        profile = await conn.fetchrow('''SELECT provider_subject, contact_email, communications_suspended_at
            FROM investor_profiles WHERE person_id=$1''', person)
        if not profile:
            raise HTTPException(404, 'Investor profile unavailable.')
        rows = await conn.fetch('''SELECT s.subscription_id,s.total_amount,coalesce(s.amount_paid,0) AS amount_paid,
            s.status,s.payment_status,s.created_at,
            EXISTS(SELECT 1 FROM investment_payment_arrangements a WHERE a.subscription_id=s.subscription_id
              AND a.status<>'cancelled') AS arrangement_managed,
            (coalesce(s.payment_proof_verified,false) AND coalesce(s.amount_paid,0)<coalesce(s.total_amount,0)) AS payment_reconciliation_required,
            coalesce(r.sent_count,0) AS sent_count,coalesce(r.cycle,1) AS cycle,
            coalesce(r.enabled,false) AS enabled,r.last_sent_at,
            mail.status AS last_email_status,mail.created_at AS last_email_queued_at,mail.sent_at AS last_email_sent_at,
            (r.enabled=true AND coalesce(r.sent_count,0)<2) AS active
            FROM share_subscriptions s
            LEFT JOIN subscription_payment_reminder_controls r ON r.subscription_id=s.subscription_id
            LEFT JOIN LATERAL (SELECT q.status,q.created_at,q.sent_at FROM email_queue q
                WHERE q.dedupe_key LIKE 'share-payment-reminder:'||s.subscription_id||':'||coalesce(r.cycle,1)::text||':%'
                ORDER BY q.created_at DESC LIMIT 1) mail ON true
            WHERE s.investor_person_id=$1 OR ($2::text IS NOT NULL AND s.user_id=$2)
            ORDER BY s.created_at DESC''', person, profile['provider_subject'])
    return {'subscriptions':[dict(row) for row in rows], 'communications_suspended':bool(profile['communications_suspended_at']),
            'can_restart':bool(can_restart)}


async def set_reminder(data, actor, can_restart=False):
    person = _person_id(data.get('person_id'))
    subscription_id = str(data.get('subscription_id') or '').strip()
    if not subscription_id or len(subscription_id)>100:
        raise HTTPException(422, 'Choose a subscription.')
    restart = data.get('restart') is True
    enabled = data.get('enabled') is True
    if restart and not can_restart:
        raise HTTPException(403, 'Only a Super Admin can restart reminders after the two-message limit.')
    async with db_transaction() as conn:
        profile = await conn.fetchrow('''SELECT provider_subject,contact_email,communications_suspended_at
            FROM investor_profiles WHERE person_id=$1 FOR UPDATE''',person)
        if not profile:
            raise HTTPException(404,'Investor profile unavailable.')
        subscription = await conn.fetchrow('''SELECT s.subscription_id,s.email AS subscription_email,s.total_amount,coalesce(s.amount_paid,0) amount_paid,
            s.status,s.payment_status,s.payment_proof_path,s.payment_proof_verified,
            u.email AS account_email,u.status AS account_status,u.email_verified
            FROM share_subscriptions s LEFT JOIN user_profiles u ON u.user_id=coalesce(s.user_id,$3::text) WHERE s.subscription_id=$1 AND
              (s.investor_person_id=$2 OR ($3::text IS NOT NULL AND s.user_id=$3)) FOR UPDATE OF s''',
            subscription_id,person,profile['provider_subject'])
        if not subscription:
            raise HTTPException(404,'Subscription not found for this investor.')
        if (enabled or restart) and await conn.fetchval('''SELECT 1 FROM investment_payment_arrangements
            WHERE subscription_id=$1 AND status<>'cancelled' ''',subscription_id):
            raise HTTPException(409,'Manage reminders through the payment arrangement for this subscription.')
        current=await conn.fetchrow('''SELECT * FROM subscription_payment_reminder_controls
            WHERE subscription_id=$1 FOR UPDATE''',subscription_id)
        if restart:
            if profile['communications_suspended_at']:
                raise HTTPException(409,'Investor communications are suspended. Restore communications before restarting reminders.')
            if subscription['account_status']!='active' or not subscription['email_verified'] or not subscription['account_email'] or subscription['account_email'].strip().lower()!=str(subscription['subscription_email'] or '').strip().lower():
                raise HTTPException(409,'The investor needs an active account with a verified matching email before reminders can be enabled.')
            if float(subscription['total_amount'] or 0) <= float(subscription['amount_paid'] or 0):
                raise HTTPException(409,'This subscription has no outstanding balance.')
            if subscription['payment_proof_path'] or subscription['payment_proof_verified']:
                raise HTTPException(409,'Payment evidence is already on file. Reconcile it before restarting reminders.')
            if current and current['sent_count'] < 2:
                raise HTTPException(409,'This reminder sequence has not reached its two-message limit.')
            await conn.execute('''INSERT INTO subscription_payment_reminder_controls
                (subscription_id,enabled,sent_count,cycle,enabled_by,enabled_at,updated_at)
                VALUES($1,true,0,coalesce((SELECT cycle+1 FROM subscription_payment_reminder_controls WHERE subscription_id=$1),1),$2,now(),now())
                ON CONFLICT(subscription_id) DO UPDATE SET enabled=true,sent_count=0,cycle=subscription_payment_reminder_controls.cycle+1,
                    enabled_by=EXCLUDED.enabled_by,enabled_at=now(),updated_at=now()''',subscription_id,actor.sub)
            action='investor.payment_reminders_restarted'
        elif enabled:
            if current and current['sent_count'] >= 2:
                raise HTTPException(403,'Two reminders have already been sent. A Super Admin must restart this sequence.')
            if profile['communications_suspended_at']:
                raise HTTPException(409,'Investor communications are suspended. Restore communications before enabling reminders.')
            if subscription['account_status']!='active' or not subscription['email_verified'] or not subscription['account_email'] or subscription['account_email'].strip().lower()!=str(subscription['subscription_email'] or '').strip().lower():
                raise HTTPException(409,'The investor needs an active account with a verified matching email before reminders can be enabled.')
            if (subscription['status'] or '').lower() in {'cancelled','completed','rejected','withdrawn'}:
                raise HTTPException(409,'This subscription is no longer open for payment reminders.')
            if float(subscription['total_amount'] or 0) <= float(subscription['amount_paid'] or 0):
                raise HTTPException(409,'This subscription has no outstanding balance.')
            if subscription['payment_proof_path'] or subscription['payment_proof_verified']:
                raise HTTPException(409,'Payment evidence is already on file. Reconcile it before sending a reminder.')
            await conn.execute('''INSERT INTO subscription_payment_reminder_controls
                (subscription_id,enabled,sent_count,cycle,enabled_by,enabled_at,updated_at)
                VALUES($1,true,0,1,$2,now(),now())
                ON CONFLICT(subscription_id) DO UPDATE SET enabled=true,enabled_by=EXCLUDED.enabled_by,
                    enabled_at=now(),updated_at=now()''',subscription_id,actor.sub)
            # If a queued reminder was cancelled while the administrator had reminders
            # switched off, re-arm that same unsent message instead of leaving the
            # subscription visibly enabled with a permanently stale dedupe record.
            cycle = int(current['cycle']) if current else 1
            reminder_number = int(current['sent_count']) + 1 if current else 1
            await conn.execute('''UPDATE email_queue SET status='pending',retry_count=0,scheduled_for=now(),last_error=NULL,updated_at=now()
                WHERE dedupe_key=$1 AND communication_scope='investor'
                  AND ((status='cancelled' AND last_error='REMINDER_NO_LONGER_DUE')
                    OR (status='failed' AND last_error='EMAIL_DELIVERY_UNAVAILABLE')) ''',
                f"share-payment-reminder:{subscription_id}:{cycle}:{reminder_number}")
            action='investor.payment_reminders_enabled'
        else:
            await conn.execute('''INSERT INTO subscription_payment_reminder_controls
                (subscription_id,enabled,enabled_by,enabled_at,updated_at) VALUES($1,false,$2,now(),now())
                ON CONFLICT(subscription_id) DO UPDATE SET enabled=false,enabled_by=EXCLUDED.enabled_by,
                    enabled_at=now(),updated_at=now()''',subscription_id,actor.sub)
            action='investor.payment_reminders_disabled'
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,$2,'subscription',$3,$4::jsonb)''',actor.sub,action,subscription_id,
            json.dumps({'person_id':str(person),'restart':restart}))
    return {'saved':True, 'message':'Reminder settings saved. Email is sent only while a balance remains and no proof is on file.'}


async def set_communications(data, actor, suspended: bool, is_super_admin: bool):
    if not is_super_admin:
        raise HTTPException(403,'Only a Super Admin can suspend or restore investor communications.')
    person=_person_id(data.get('person_id'))
    reason=str(data.get('reason') or '').strip()
    if not reason or len(reason)>500:
        raise HTTPException(422,'Enter a short reason (up to 500 characters).')
    async with db_transaction() as conn:
        profile=await conn.fetchrow('''SELECT provider_subject FROM investor_profiles WHERE person_id=$1 FOR UPDATE''',person)
        if not profile:
            raise HTTPException(404,'Investor profile unavailable.')
        if suspended:
            await conn.execute('''UPDATE investor_profiles SET communications_suspended_at=now(),
                communications_suspension_reason=$2,communications_suspended_by=$3,updated_at=now() WHERE person_id=$1''',
                person,reason,actor.sub)
            await conn.execute('''UPDATE subscription_payment_reminder_controls SET enabled=false,
                cycle=cycle+1,updated_at=now() WHERE subscription_id IN(
                    SELECT s.subscription_id FROM share_subscriptions s WHERE s.investor_person_id=$1 OR
                      ($2::text IS NOT NULL AND s.user_id=$2)) AND enabled=true''',person,profile['provider_subject'])
            await conn.execute('''UPDATE email_queue SET status='cancelled',last_error='INVESTOR_COMMUNICATIONS_SUSPENDED',updated_at=now()
                WHERE communication_scope='investor' AND status IN ('pending','retrying','processing')
                AND ((recipient_id IS NOT NULL AND recipient_id=$1) OR lower(recipient_email)=lower(coalesce(
                    (SELECT coalesce(nullif(trim(i.contact_email),''),u.email) FROM investor_profiles i
                     LEFT JOIN user_profiles u ON u.user_id=i.provider_subject WHERE i.person_id=$2),'')))''',
                profile['provider_subject'],person)
            action='investor.communications_suspended'
        else:
            await conn.execute('''UPDATE investor_profiles SET communications_suspended_at=NULL,
                communications_suspension_reason=NULL,communications_suspended_by=NULL,updated_at=now() WHERE person_id=$1''',person)
            action='investor.communications_restored'
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,$2,'person',$3,$4::jsonb)''',actor.sub,action,str(person),json.dumps({'reason':reason}))
    return {'saved':True,'message':'Investor communications suspended.' if suspended else 'Investor communications restored.'}


async def mandate_list(person_id, is_super_admin=False):
    person=_person_id(person_id)
    async with db_connection() as conn:
        rows=await conn.fetch('''SELECT m.id::text,m.delegated_user_id,m.reason,m.status,m.appointed_at,
            u.full_name,u.email,d.id::text AS evidence_document_id,d.filename AS evidence_filename
            FROM shareholder_admin_mandates m LEFT JOIN user_profiles u ON u.user_id=m.delegated_user_id
            LEFT JOIN investor_dossier_documents d ON d.id=m.evidence_document_id
            WHERE m.person_id=$1 ORDER BY m.appointed_at DESC''',person)
        documents=await conn.fetch('''SELECT id::text,document_kind,filename,content_type,file_size_bytes,created_at
            FROM investor_dossier_documents WHERE person_id=$1 ORDER BY created_at DESC''',person)
        admins=[]
        if is_super_admin:
            admins=await conn.fetch('''SELECT DISTINCT u.user_id,u.full_name,u.email
                FROM user_profiles u JOIN user_roles ur ON ur.user_id=u.user_id JOIN roles r ON r.id=ur.role_id
                WHERE r.role_name IN ('admin','super_admin') AND u.status='active' ORDER BY u.full_name''')
    return {'mandates':[dict(row) for row in rows], 'administrators':[dict(row) for row in admins],
            'documents':[dict(row) for row in documents]}


async def set_share_admin(data, actor, is_super_admin=False):
    if not is_super_admin:
        raise HTTPException(403,'Only a Super Admin can delegate shareholder administration.')
    person=_person_id(data.get('person_id'))
    target=str(data.get('admin_user_id') or '').strip()
    reason=str(data.get('reason') or '').strip()
    document_id=data.get('evidence_document_id')
    if not target or len(target)>128 or len(reason)<5 or len(reason)>500:
        raise HTTPException(422,'Choose an administrator and enter a reason for the delegation.')
    if not document_id:
        raise HTTPException(422,'Attach the written authority before delegating shareholder administration.')
    try: document_uuid=uuid.UUID(str(document_id))
    except (ValueError,TypeError): raise HTTPException(422,'Choose valid mandate evidence.') from None
    async with db_transaction() as conn:
        member=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM investor_profiles i JOIN cap_table_working_records c ON c.person_id=i.person_id
            WHERE i.person_id=$1 AND c.kind='member_register' AND coalesce(c.reconciliation_status,'') NOT IN ('excluded','withdrawn'))''',person)
        if not member:
            raise HTTPException(409,'Delegation is available for shareholders with a working-register record.')
        allowed=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM user_profiles u JOIN user_roles ur ON ur.user_id=u.user_id
            JOIN roles r ON r.id=ur.role_id WHERE u.user_id=$1 AND u.status='active' AND r.role_name IN ('admin','super_admin'))''',target)
        if not allowed:
            raise HTTPException(422,'Choose an active administrator account.')
        if not await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM investor_dossier_documents
            WHERE id=$1 AND person_id=$2 AND document_kind='share_admin_mandate')''',document_uuid,person):
            raise HTTPException(422,'Mandate evidence must be attached to this shareholder record.')
        await conn.execute('''UPDATE shareholder_admin_mandates SET status='revoked',revoked_by=$2,revoked_at=now()
            WHERE person_id=$1 AND status='active' ''',person,actor.sub)
        mandate=await conn.fetchrow('''INSERT INTO shareholder_admin_mandates(person_id,delegated_user_id,reason,
            evidence_document_id,appointed_by) VALUES($1,$2,$3,$4,$5) RETURNING id::text''',
            person,target,reason,document_uuid,actor.sub)
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'shareholder.admin_mandate_created','person',$2,$3::jsonb)''',actor.sub,str(person),
            json.dumps({'mandate_id':mandate['id'],'delegated_user_id':target,'has_evidence':bool(document_uuid)}))
    return {'saved':True,'mandate_id':mandate['id'],'message':'Share administration delegation recorded. Legal ownership and share balances are unchanged.'}


async def revoke_share_admin(data,actor,is_super_admin=False):
    if not is_super_admin:
        raise HTTPException(403,'Only a Super Admin can revoke shareholder administration.')
    try: mandate_id=uuid.UUID(str(data.get('mandate_id')))
    except (ValueError,TypeError): raise HTTPException(422,'Choose a valid active delegation.') from None
    reason=str(data.get('reason') or '').strip()
    if not reason or len(reason)>500: raise HTTPException(422,'Enter a short reason for revoking this delegation.')
    async with db_transaction() as conn:
        row=await conn.fetchrow('''UPDATE shareholder_admin_mandates SET status='revoked',revoked_by=$2,
            revoked_at=now() WHERE id=$1 AND status='active' RETURNING person_id::text''',mandate_id,actor.sub)
        if not row: raise HTTPException(404,'Active delegation unavailable.')
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'shareholder.admin_mandate_revoked','person',$2,$3::jsonb)''',actor.sub,row['person_id'],
            json.dumps({'mandate_id':str(mandate_id),'reason':reason}))
    return {'saved':True,'message':'Share administration delegation revoked. The shareholding remains unchanged.'}
