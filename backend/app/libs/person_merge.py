"""Reconcile a reviewed imported investor with one verified Citizen account."""
import json
import uuid
from fastapi import HTTPException
from app.libs.database import db_transaction
from app.libs.platform_people import ensure_person


async def merge_investor(data, actor):
    try:
        source=uuid.UUID(str(data["source_id"]))
        subject=str(uuid.UUID(str(data["user_id"])))
        reason=str(data["reason"]).strip()
        if data.get("confirmed") is not True or not 10 <= len(reason) <= 1000:
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, "Confirm the identity and provide a review reason.") from None
    async with db_transaction() as conn:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", "person-merge:"+str(source))
        prior=await conn.fetchrow("SELECT target_id FROM platform.person_merge WHERE source_id=$1",source)
        if prior:
            return {"merged":True,"target_id":str(prior["target_id"])}
        src=await conn.fetchrow("""SELECT i.*,p.display_name FROM investor_profiles i
            JOIN platform.person p ON p.id=i.person_id WHERE i.person_id=$1 AND p.status='active' FOR UPDATE OF i,p""",source)
        account=await conn.fetchrow("SELECT * FROM user_profiles WHERE user_id=$1 FOR UPDATE",subject)
        if not src or src["entity_type"]!="person" or src["provider_subject"] or not account or not account["email_verified"] or account["status"]!="active":
            raise HTTPException(409,"Choose an unlinked individual investor and an active, verified account.")
        if await conn.fetchval("SELECT EXISTS(SELECT 1 FROM platform.identity_mapping WHERE person_id=$1)",source):
            raise HTTPException(409,"The source already has an identity. Separate account review is required.")
        target=uuid.UUID((await ensure_person(conn,subject))["person_id"])
        if source==target or await conn.fetchval("SELECT status FROM platform.person WHERE id=$1",target)!="active":
            raise HTTPException(409,"The destination identity is unavailable.")
        if await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM share_subscriptions
            WHERE investor_person_id=$1 AND user_id IS NOT NULL AND user_id<>$2)""",source,subject):
            raise HTTPException(409,"A subscription belongs to a different account. Review it first.")
        dest=await conn.fetchrow("SELECT * FROM investor_profiles WHERE person_id=$1 FOR UPDATE",target)
        if dest and (dest["entity_type"]!="person" or dest["provider_subject"] not in (None,subject)):
            raise HTTPException(409,"The destination investor profile conflicts with this account.")
        if await conn.fetchval("""SELECT EXISTS(SELECT 1 FROM shareholder_admin_mandates a
            JOIN shareholder_admin_mandates b ON b.person_id=$2 AND b.status='active'
            WHERE a.person_id=$1 AND a.status='active')""",source,target):
            raise HTTPException(409,"Both records have active management mandates. Review them first.")
        if not dest:
            await conn.execute("""INSERT INTO investor_profiles(person_id,source_key,entity_type,contact_email,
                contact_phone,contact_status,provider_subject,activation_status,relationship,source_link,source_date,
                investment_purpose,communications_suspended_at,communications_suspension_reason,communications_suspended_by)
                SELECT $2,'merged:'||person_id::text,entity_type,$3,contact_phone,'unique_email',$4,'linked',
                relationship,source_link,source_date,investment_purpose,communications_suspended_at,
                communications_suspension_reason,communications_suspended_by FROM investor_profiles WHERE person_id=$1""",
                source,target,account["email"],subject)
        else:
            await conn.execute("""UPDATE investor_profiles SET provider_subject=$2,activation_status='linked',
                contact_email=$3,contact_status='unique_email',version=version+1,updated_at=now()
                WHERE person_id=$1""",target,subject,account["email"])
            # A communication suspension must survive consolidation.
            await conn.execute("""UPDATE investor_profiles d SET communications_suspended_at=s.communications_suspended_at,
                communications_suspension_reason=s.communications_suspension_reason,
                communications_suspended_by=s.communications_suspended_by FROM investor_profiles s
                WHERE d.person_id=$2 AND s.person_id=$1 AND s.communications_suspended_at IS NOT NULL
                  AND d.communications_suspended_at IS NULL""",source,target)
        await conn.execute("""UPDATE user_profiles u SET phone=coalesce(nullif(trim(u.phone),''),i.contact_phone,u.phone),
            investment_purpose=coalesce(nullif(trim(u.investment_purpose),''),i.investment_purpose,u.investment_purpose),
            version=u.version+1,updated_at=now() FROM investor_profiles i
            WHERE u.user_id=$2 AND i.person_id=$1""",source,subject)
        await conn.execute("""UPDATE investor_beneficiaries SET is_self=false,profile_status='inactive',updated_at=now()
            WHERE person_id=$1 AND is_self AND EXISTS(SELECT 1 FROM investor_beneficiaries WHERE person_id=$2 AND is_self)""",source,target)
        for table in ("investor_beneficiaries","investor_dossier_documents","shareholder_admin_mandates",
                      "investor_certificate_evidence","investor_source_records","cap_table_working_records"):
            await conn.execute(f"UPDATE {table} SET person_id=$2 WHERE person_id=$1",source,target)
        await conn.execute("""UPDATE investor_documents s SET person_id=$2 WHERE s.person_id=$1
            AND NOT EXISTS(SELECT 1 FROM investor_documents d WHERE d.person_id=$2 AND d.drive_file_id=s.drive_file_id)""",source,target)
        await conn.execute("""UPDATE share_subscriptions SET investor_person_id=$2,user_id=coalesce(user_id,$3),
            updated_at=now() WHERE investor_person_id=$1""",source,target,subject)
        await conn.execute("UPDATE investor_profiles SET activation_status='excluded',version=version+1,updated_at=now() WHERE person_id=$1",source)
        await conn.execute("UPDATE platform.person SET status='closed',version=version+1,updated_at=now() WHERE id=$1",source)
        await conn.execute("INSERT INTO platform.person_merge(source_id,target_id,actor,reason) VALUES($1,$2,$3,$4)",source,target,actor.sub,reason)
        await conn.execute("""UPDATE platform.migration_review SET status='resolved'
            WHERE kind='investor_profile_identity' AND subject_key=$1 AND status='open'""",str(source))
        await conn.execute("""INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'person.investor_merged','person',$2,$3::jsonb)""",actor.sub,str(target),
            json.dumps({"source_id":str(source),"reason":reason}))
        return {"merged":True,"target_id":str(target)}
