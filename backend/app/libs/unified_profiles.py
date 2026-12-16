"""Link investment records to the verified Citizen person and reuse shared answers."""
import uuid

from fastapi import HTTPException

from app.libs.platform_people import ensure_person


async def ensure_investor_profile(conn, subject, *, full_name=None, phone=None, id_number=None):
    """Call in the subscription transaction after validating the account identity."""
    person = await ensure_person(conn, subject)
    person_id = uuid.UUID(person['person_id'])
    verified = await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM platform.identity_mapping m
        WHERE m.person_id=$1 AND m.provider='stack_auth' AND m.subject=$2 AND m.status='verified'
          AND NOT EXISTS(SELECT 1 FROM platform.identity_mapping other WHERE other.person_id=m.person_id
            AND other.provider='stack_auth' AND other.status='verified' AND other.subject<>m.subject))''', person_id, subject)
    if not verified:
        raise HTTPException(409, 'This account identity needs review before an investor profile can be linked.')
    profile = await conn.fetchrow('SELECT * FROM user_profiles WHERE user_id=$1 FOR UPDATE', subject)
    if not profile:
        raise HTTPException(409, 'Complete your Citizen account before subscribing.')
    if profile['id_number'] and id_number and profile['id_number'].strip() != id_number.strip():
        raise HTTPException(409, 'The identity number differs from your Citizen profile. Review it before subscribing.')
    existing = await conn.fetchrow('SELECT * FROM investor_profiles WHERE person_id=$1 FOR UPDATE', person_id)
    if existing and (existing['entity_type'] != 'person' or existing['provider_subject'] not in (None, subject)):
        raise HTTPException(409, 'The investor identity needs administrator review.')
    await conn.execute('''UPDATE user_profiles SET
        full_name=CASE WHEN nullif(trim(full_name),'') IS NULL OR lower(trim(full_name))=lower(trim(email))
            THEN coalesce(nullif(trim($2),''),full_name) ELSE full_name END,
        phone=coalesce(nullif(trim(phone),''),nullif(trim($6),''),nullif(trim($3),''),phone),
        id_number=coalesce(nullif(trim(id_number),''),nullif(trim($4),''),id_number),
        investment_purpose=coalesce(nullif(trim(investment_purpose),''),$5,investment_purpose),
        version=version+1,updated_at=now()
        WHERE user_id=$1 AND ((nullif(trim(full_name),'') IS NULL OR lower(trim(full_name))=lower(trim(email)))
            AND nullif(trim($2),'') IS NOT NULL OR nullif(trim(phone),'') IS NULL AND coalesce(nullif(trim($6),''),nullif(trim($3),'')) IS NOT NULL
            OR nullif(trim(id_number),'') IS NULL AND nullif(trim($4),'') IS NOT NULL
            OR nullif(trim(investment_purpose),'') IS NULL AND nullif(trim($5),'') IS NOT NULL)''',
        subject, full_name, phone, id_number, existing['investment_purpose'] if existing else None,
        existing['contact_phone'] if existing else None)
    await conn.execute('''INSERT INTO investor_profiles(person_id,source_key,entity_type,contact_email,contact_phone,
        contact_status,provider_subject,activation_status,relationship,source_date,investment_purpose)
        SELECT $1,'live:'||u.user_id,'person',u.email,nullif(trim(u.phone),''),
          CASE WHEN u.email_verified THEN 'unique_email' ELSE 'review' END,u.user_id,'linked',
          'Live investment account',CURRENT_DATE,u.investment_purpose FROM user_profiles u WHERE u.user_id=$2
        ON CONFLICT(person_id) DO UPDATE SET provider_subject=EXCLUDED.provider_subject,
          contact_phone=EXCLUDED.contact_phone,investment_purpose=EXCLUDED.investment_purpose,
          activation_status='linked',version=investor_profiles.version+1,updated_at=now()''', person_id, subject)
    return person_id


async def link_subscription_profile(conn, subscription_id, subject, **answers):
    person_id = await ensure_investor_profile(conn, subject, **answers)
    await conn.execute('''UPDATE share_subscriptions SET investor_person_id=$1,updated_at=now()
        WHERE subscription_id=$2 AND user_id=$3 AND investor_person_id IS NULL''', person_id, subscription_id, subject)
    return person_id
