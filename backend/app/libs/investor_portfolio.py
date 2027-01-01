"""Canonical investor portfolios and private certificate previews."""
import uuid
import json
from fastapi import HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from app import runtime
from app.libs.database import db_connection
from app.libs.investor_certificate_preview import preview_certificate, TEMPLATE_SOURCE


async def include_registered_investors(conn):
    """Keep future live subscribers visible alongside the reviewed historical import."""
    from app.libs.platform_people import ensure_person
    rows=await conn.fetch("""SELECT p.user_id,p.email,p.phone,p.email_verified FROM user_profiles p
        WHERE NOT EXISTS(SELECT 1 FROM investor_profiles i WHERE i.provider_subject=p.user_id)
        AND NOT EXISTS(SELECT 1 FROM invitations qa WHERE qa.accepted_by=p.user_id
            AND qa.message='Citizen QA 20261114')
        AND (EXISTS(SELECT 1 FROM user_roles u JOIN roles r ON r.id=u.role_id
            WHERE u.user_id=p.user_id AND r.role_name IN ('investor','shareholder'))
            OR EXISTS(SELECT 1 FROM share_subscriptions s WHERE s.user_id=p.user_id AND s.status!='cancelled'))
        ORDER BY p.user_id LIMIT 500""")
    for row in rows:
        person=await ensure_person(conn,row['user_id'])
        await conn.execute("""INSERT INTO investor_profiles(person_id,source_key,entity_type,contact_email,contact_phone,
            contact_status,provider_subject,activation_status,relationship,source_date)
            VALUES($1,$2,'person',$3,$4,$5,$6,'linked','Existing live investment account',CURRENT_DATE)
            ON CONFLICT DO NOTHING""",uuid.UUID(person['person_id']),'live:'+row['user_id'],row['email'],row['phone'],
            'unique_email' if row['email_verified'] else 'review',row['user_id'])


def person_key(value):
    try:
        return uuid.UUID(value)
    except (ValueError,TypeError):
        raise HTTPException(422,'Select an investor profile.') from None


async def investor_portfolio(person_id):
    key=person_key(person_id)
    async with db_connection() as conn:
        # Keep older production databases compatible while the additive migration is applied.
        await conn.execute("ALTER TABLE cap_table_working_records ADD COLUMN IF NOT EXISTS cb_number text")
        await conn.execute("ALTER TABLE investor_profiles ADD COLUMN IF NOT EXISTS cb_number text")
        await conn.execute("""UPDATE cap_table_working_records
            SET cb_number=NULLIF(upper(trim(reference)), '')
            WHERE cb_number IS NULL AND reference IS NOT NULL
              AND upper(trim(reference)) ~ '^CB[0-9]+(-[0-9]{2,})?$'""")
        await conn.execute("""UPDATE investor_profiles i SET cb_number=source.cb_number
            FROM (SELECT person_id,min(cb_number) AS cb_number FROM cap_table_working_records
                  WHERE person_id IS NOT NULL AND cb_number IS NOT NULL GROUP BY person_id) source
            WHERE i.person_id=source.person_id AND i.cb_number IS NULL""")
        profile=await conn.fetchrow("""SELECT i.*,p.display_name FROM investor_profiles i
            JOIN platform.person p ON p.id=i.person_id WHERE i.person_id=$1""",key)
        if not profile:
            raise HTTPException(404,'Investor profile unavailable.')
        if profile['entity_type']=='person':
            await conn.execute('''INSERT INTO investor_beneficiaries(person_id,full_name,identity_type,identity_number,
                nationality,relationship,is_self,profile_status,created_by)
                SELECT i.person_id,coalesce(nullif(trim(u.full_name),''),p.display_name,'Shareholder'),
                    CASE WHEN nullif(trim(u.id_number),'') IS NULL THEN 'unknown' ELSE 'national_id' END,
                    nullif(trim(u.id_number),''),nullif(trim(u.nationality),''),'Self — initial record',true,
                    CASE WHEN nullif(trim(u.id_number),'') IS NOT NULL AND nullif(trim(u.nationality),'') IS NOT NULL
                        THEN 'ready' ELSE 'needs_information' END,'system:investor-portfolio'
                FROM investor_profiles i JOIN platform.person p ON p.id=i.person_id
                LEFT JOIN user_profiles u ON u.user_id=i.provider_subject
                WHERE i.person_id=$1 AND (
                    EXISTS(SELECT 1 FROM cap_table_working_records c
                        WHERE c.person_id=i.person_id AND c.kind='member_register' AND c.quantity>0
                          AND coalesce(c.reconciliation_status,'') NOT IN ('excluded','withdrawn'))
                    OR EXISTS(SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id
                        WHERE ur.user_id=i.provider_subject AND r.role_name='shareholder'))
                ON CONFLICT (person_id) WHERE is_self DO UPDATE SET
                    full_name=CASE WHEN investor_beneficiaries.full_name='Shareholder' THEN EXCLUDED.full_name ELSE investor_beneficiaries.full_name END,
                    identity_type=CASE WHEN investor_beneficiaries.identity_number IS NULL THEN EXCLUDED.identity_type ELSE investor_beneficiaries.identity_type END,
                    identity_number=coalesce(investor_beneficiaries.identity_number,EXCLUDED.identity_number),
                    nationality=coalesce(investor_beneficiaries.nationality,EXCLUDED.nationality),
                    profile_status=CASE WHEN investor_beneficiaries.profile_status='needs_information'
                        AND EXCLUDED.profile_status='ready' THEN 'ready' ELSE investor_beneficiaries.profile_status END,
                    updated_at=now()''',key)
        holdings=await conn.fetch("""SELECT source_sheet,source_row,kind,quantity,reference,cb_number,source_status,
            reconciliation_status,review_note,units_under_review,source_date FROM cap_table_working_records
            WHERE person_id=$1 ORDER BY kind,source_row""",key)
        subscriptions=await conn.fetch("""SELECT subscription_id,num_shares,share_class,total_amount,amount_paid,status,instrument_type
            FROM share_subscriptions WHERE user_id=$1 OR investor_person_id=$2 ORDER BY created_at DESC""",profile['provider_subject'],key)
        certificates=await conn.fetch("""SELECT certificate_number,shares_count,share_class,status,issue_date
            FROM share_certificates WHERE user_id=$1 ORDER BY issue_date DESC""",profile['provider_subject'])
        documents=await conn.fetch('SELECT title,source_url,review_note FROM investor_documents WHERE person_id=$1 ORDER BY title',key)
        evidence=await conn.fetch('''SELECT source_sheet,source_row,source_date,source_url,source_data,review_note,review_status
            FROM investor_source_records WHERE person_id=$1 ORDER BY source_sheet,source_row''',key)
        certificate_evidence=await conn.fetch('''SELECT evidence_key,reference,filename,source_kind,stamp_status,
            sample_required,match_status,email_evidence,review_note FROM investor_certificate_evidence
            WHERE person_id=$1 ORDER BY reference,source_kind,filename''',key)
        signing_packs=await conn.fetch('''SELECT d.subscription_id,d.document_reference,d.version,d.status,d.last_issue,d.drive_url
            FROM investor_signing_packs d JOIN share_subscriptions s ON s.subscription_id=d.subscription_id
            WHERE (s.investor_person_id=$1 OR (s.user_id=$2 AND $2 IS NOT NULL))
            AND d.status<>'superseded' ''',key,profile['provider_subject'])
        safe_documents=await conn.fetch('''SELECT d.id::text,d.subscription_id,d.version,d.status,d.pdf_sha256,
            d.prepared_at,d.investor_signed_at FROM investor_safe_documents d
            JOIN share_subscriptions s ON s.subscription_id=d.subscription_id
            WHERE s.investor_person_id=$1 OR (s.user_id=$2 AND $2 IS NOT NULL)
            ORDER BY d.prepared_at DESC''',key,profile['provider_subject'])
        beneficiaries=await conn.fetch('''SELECT id::text,full_name,identity_type,identity_number,nationality,
            relationship,is_self,profile_status,updated_at FROM investor_beneficiaries
            WHERE person_id=$1 AND profile_status<>'inactive' ORDER BY is_self DESC,created_at''',key)
        dossier_documents=await conn.fetch('''SELECT d.id::text,d.document_kind,d.beneficiary_id::text,d.filename,
            d.content_type,d.file_size_bytes,d.created_at,u.full_name AS uploaded_by_name
            FROM investor_dossier_documents d LEFT JOIN user_profiles u ON u.user_id=d.uploaded_by
            WHERE d.person_id=$1 ORDER BY d.created_at DESC''',key)
        mandates=await conn.fetch('''SELECT m.id::text,m.delegated_user_id,m.reason,m.status,m.appointed_at,
            p.full_name AS delegate_name,p.email AS delegate_email,m.evidence_document_id::text,
            d.filename AS evidence_filename FROM shareholder_admin_mandates m
            LEFT JOIN user_profiles p ON p.user_id=m.delegated_user_id
            LEFT JOIN investor_dossier_documents d ON d.id=m.evidence_document_id
            WHERE m.person_id=$1 ORDER BY m.appointed_at DESC''',key)
    return {'person_id':str(key),'name':profile['display_name'],'email':profile['contact_email'],
        'cb_number':profile['cb_number'],
        'contact_status':profile['contact_status'],'activation_status':profile['activation_status'],
        'holdings':[dict(row) for row in holdings],'subscriptions':[dict(row) for row in subscriptions],
        'source_evidence':[{**dict(row),'source_data':json.loads(row['source_data']) if isinstance(row['source_data'],str) else row['source_data']} for row in evidence],
        'certificate_evidence':[{**dict(row),'email_evidence':json.loads(row['email_evidence']) if isinstance(row['email_evidence'],str) else row['email_evidence']} for row in certificate_evidence],
        'safe_documents':[dict(row) for row in safe_documents],
        'beneficiaries':[dict(row) for row in beneficiaries],
        'dossier_documents':[dict(row) for row in dossier_documents],
        'share_admin_mandates':[dict(row) for row in mandates],
        'signing_packs':[dict(row) for row in signing_packs],
        'certificates':[dict(row) for row in certificates],'source_documents':[dict(row) for row in documents],'template_source':TEMPLATE_SOURCE}


async def certificate_response(data,actor):
    key=person_key(data.get('person_id'))
    async with db_connection() as conn:
        profile=await conn.fetchrow("""SELECT i.provider_subject,p.display_name FROM investor_profiles i
            JOIN platform.person p ON p.id=i.person_id WHERE i.person_id=$1""",key)
        if not profile:
            raise HTTPException(404,'Investor profile unavailable.')
        certificate=data.get('certificate_number')
        if data.get('evidence_key'):
            from app.libs.certificate_evidence import reviewed_certificate
            pdf=await reviewed_certificate(conn,key,data['evidence_key'])
        elif certificate:
            if not isinstance(certificate,str) or len(certificate)>80:
                raise HTTPException(422,'Select a certificate.')
            stored=await conn.fetchrow("""SELECT pdf_storage_key,status FROM share_certificates
                WHERE certificate_number=$1 AND user_id=$2""",certificate,profile['provider_subject'])
            if not stored or not stored['pdf_storage_key']:
                raise HTTPException(404,'This certificate file is unavailable.')
            try:
                pdf=await run_in_threadpool(runtime.storage.binary.get,stored['pdf_storage_key'])
            except FileNotFoundError:
                raise HTTPException(404,'Certificate file unavailable. Review the document record.') from None
        else:
            line=data.get('source_row')
            sheet=data.get('source_sheet')
            if type(line) is not int or not isinstance(sheet,str) or len(sheet)>150:
                raise HTTPException(422,'Select a portfolio record.')
            row=await conn.fetchrow("""SELECT * FROM cap_table_working_records
                WHERE person_id=$1 AND source_row=$2 AND source_sheet=$3""",key,line,sheet)
            if not row or row['reconciliation_status'] in ('excluded','withdrawn') or row['quantity']<=0:
                raise HTTPException(409,'This portfolio record is not available for a certificate preview.')
            from app.libs.certificate_evidence import requires_sample
            sample=await requires_sample(conn,key,row['reference'],unpaid=True)
            pdf=await run_in_threadpool(preview_certificate,profile['display_name'],row['quantity'],
                row['reference'] or 'WORKING-'+str(key)[:8]+'-'+str(line),
                str(row['source_date']),row['kind']!='member_register',sample)
        await conn.execute("""INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'investor.certificate_previewed','person',$2,'{}'::jsonb)""",actor.sub,str(key))
    return Response(pdf,media_type='application/pdf',headers={
        'Content-Disposition':'inline; filename="citizen-certificate.pdf"',
        'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff',
    })
