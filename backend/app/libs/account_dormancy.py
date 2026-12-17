"""Legally reviewed, per-person account restrictions with an independent recovery route."""
import json
import uuid

from fastapi import HTTPException

from app.libs.database import db_connection, db_transaction


async def active_restrictions(conn, subject):
    return await conn.fetch('''SELECT r.id,r.arrangement_id,r.status,r.review_note,a.subscription_id
        FROM investment_account_restrictions r JOIN investment_payment_arrangements a ON a.id=r.arrangement_id
        WHERE r.user_id=$1 AND r.status IN ('active','requested') ORDER BY r.created_at DESC''', subject)


async def is_privileged(conn, subject):
    return await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM user_roles u JOIN roles r ON r.id=u.role_id
        WHERE u.user_id=$1 AND r.role_name IN ('super_admin','admin','staff','back_office','board_member'))''',subject)


async def candidates(conn, arrangement_id):
    # A name or email alone cannot establish beneficiary identity. The reviewer must
    # independently confirm each matching identity and the legal basis for restricting it.
    return await conn.fetch('''SELECT b.id AS beneficiary_id,min(p.user_id) AS user_id,min(p.full_name) AS full_name
        FROM investment_payment_arrangements a JOIN share_subscriptions s USING(subscription_id)
        JOIN investor_beneficiaries b ON b.person_id=s.investor_person_id AND NOT b.is_self
          AND b.profile_status='ready' AND b.identity_type IN ('national_id','passport')
        JOIN user_profiles p ON regexp_replace(upper(p.id_number),'[^A-Z0-9]','','g')=
          regexp_replace(upper(b.identity_number),'[^A-Z0-9]','','g')
          AND lower(coalesce(nullif(p.id_type,''),p.identity_type,''))=b.identity_type
          AND lower(trim(coalesce(p.nationality,'')))=lower(trim(b.nationality))
        JOIN platform.identity_mapping m ON m.subject=p.user_id AND m.provider='stack_auth' AND m.status='verified'
        WHERE a.id=$1 AND p.status='active' AND p.email_verified=true AND p.user_id<>a.investor_user_id
          AND length(regexp_replace(upper(b.identity_number),'[^A-Z0-9]','','g'))>=5
          AND NOT EXISTS(SELECT 1 FROM user_roles u JOIN roles r ON r.id=u.role_id WHERE u.user_id=p.user_id
            AND r.role_name IN ('super_admin','admin','staff','back_office','board_member'))
        GROUP BY b.id HAVING count(DISTINCT p.user_id)=1''',arrangement_id)


async def restrict(conn, row, data, actor):
    reference=str(data.get('legal_review_reference') or '').strip()
    if data.get('legal_review_confirmed') is not True or not 10<=len(reference)<=1000:
        raise HTTPException(422,'Record the legal review authorising full-account restriction and its evidence reference.')
    if await is_privileged(conn,row['investor_user_id']):
        raise HTTPException(409,'Privileged accounts require a separate access review.')
    selected=data.get('beneficiary_ids',[])
    if not isinstance(selected,list) or len(selected)>100 or any(not isinstance(x,str) for x in selected):
        raise HTTPException(422,'Select only individually reviewed beneficiaries.')
    available={str(c['beneficiary_id']):c for c in await candidates(conn,row['id'])}
    if len(set(selected))!=len(selected) or any(x not in available for x in selected):
        raise HTTPException(409,'A selected beneficiary could not be matched to a verified, non-privileged account.')
    targets=[(row['investor_user_id'],None)]+[(available[x]['user_id'],available[x]['beneficiary_id']) for x in selected]
    if len({subject for subject,_ in targets})!=len(targets):
        raise HTTPException(409,'The selected beneficiary records refer to the same account.')
    for subject,beneficiary in targets:
        await conn.execute('''INSERT INTO investment_account_restrictions
            (arrangement_id,user_id,beneficiary_id,legal_review_reference,approved_by) VALUES($1,$2,$3,$4,$5)''',
            row['id'],subject,beneficiary,reference,actor)


async def status(subject):
    async with db_connection() as conn:
        rows=await active_restrictions(conn,subject)
    return {'restricted':bool(rows),'restrictions':[dict(r) for r in rows]}


async def request_reactivation(subject,data):
    reason=str(data.get('reason') or '').strip()
    try: key=uuid.UUID(str(data.get('id')))
    except (TypeError,ValueError): raise HTTPException(422,'Choose a valid restriction.') from None
    if not 10<=len(reason)<=1000: raise HTTPException(422,'Explain your request in 10–1,000 characters.')
    async with db_transaction() as conn:
        result=await conn.execute('''UPDATE investment_account_restrictions SET status='requested',
            request_reason=$3,requested_at=now() WHERE id=$1 AND user_id=$2 AND status='active' ''',key,subject,reason)
        if result!='UPDATE 1': raise HTTPException(409,'This request is already pending or unavailable.')
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'investment.dormancy_requested','restriction',$2,'{}'::jsonb)''',subject,str(key))
    return {'status':'requested'}


async def review(data,actor):
    try: key=uuid.UUID(str(data.get('id')))
    except (TypeError,ValueError): raise HTTPException(422,'Choose a valid restriction.') from None
    note=str(data.get('note') or '').strip()
    if type(data.get('approve')) is not bool or not 10<=len(note)<=1000:
        raise HTTPException(422,'Record the legal review decision and evidence reference.')
    async with db_transaction() as conn:
        result=await conn.execute('''UPDATE investment_account_restrictions SET status=$2,review_note=$3,
            reviewed_by=$4,reviewed_at=now() WHERE id=$1 AND status='requested' ''',key,
            'released' if data['approve'] else 'active',note,actor)
        if result!='UPDATE 1': raise HTTPException(409,'No pending reactivation request exists.')
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'investment.dormancy_reviewed','restriction',$2,$3::jsonb)''',actor,str(key),
            json.dumps({'approved':data['approve'],'note':note}))
    return {'status':'released' if data['approve'] else 'active'}
