"""Private shareholder-beneficiary and investor dossier document endpoints."""
import re
import uuid
from typing import Optional

from fastapi import HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from typing import Annotated, Literal

from app import runtime
from app.auth import AuthorizedUser
from app.libs.database import db_connection, db_transaction

MAX_BYTES = 10 * 1024 * 1024


def _uuid(value, message='Choose a valid record.'):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(422, message) from None


async def _member_profile(conn, user):
    row = await conn.fetchrow('''SELECT i.person_id,p.display_name,
            coalesce(up.full_name,p.display_name) AS full_name,up.id_number,up.nationality
        FROM investor_profiles i JOIN platform.person p ON p.id=i.person_id
        LEFT JOIN platform.identity_mapping m ON m.person_id=i.person_id AND m.provider='stack_auth' AND m.status='verified'
        LEFT JOIN user_profiles up ON up.user_id=$1
        WHERE i.provider_subject=$1 OR m.subject=$1 ORDER BY (i.provider_subject=$1) DESC LIMIT 1''', user.sub)
    if not row:
        raise HTTPException(404, 'Your investor profile is not linked yet. Contact support to link your shareholder record.')
    is_member = await conn.fetchval('''SELECT
        EXISTS(SELECT 1 FROM cap_table_working_records c
            WHERE c.person_id=$1 AND c.kind='member_register' AND c.quantity>0
              AND coalesce(c.reconciliation_status,'') NOT IN ('excluded','withdrawn'))
        OR EXISTS(SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id
            WHERE ur.user_id=$2 AND r.role_name='shareholder')''',
        row['person_id'],user.sub)
    if not is_member:
        raise HTTPException(403, 'Beneficiary records are available to registered shareholders.')
    beneficiary_id = await conn.fetchval('''INSERT INTO investor_beneficiaries(person_id,full_name,identity_type,
        identity_number,nationality,relationship,is_self,profile_status,created_by)
        VALUES($1,coalesce(nullif(trim($2),''),'Shareholder'),
            CASE WHEN nullif(trim($3),'') IS NULL THEN 'unknown' ELSE 'national_id' END,
            nullif(trim($3),''),nullif(trim($4),''),'Self — initial record',true,
            CASE WHEN nullif(trim($3),'') IS NOT NULL AND nullif(trim($4),'') IS NOT NULL THEN 'ready' ELSE 'needs_information' END,$5)
        ON CONFLICT(person_id) WHERE is_self DO UPDATE SET
            full_name=CASE WHEN investor_beneficiaries.full_name='Shareholder' THEN EXCLUDED.full_name ELSE investor_beneficiaries.full_name END,
            identity_type=CASE WHEN investor_beneficiaries.identity_number IS NULL THEN EXCLUDED.identity_type ELSE investor_beneficiaries.identity_type END,
            identity_number=coalesce(investor_beneficiaries.identity_number,EXCLUDED.identity_number),
            nationality=coalesce(investor_beneficiaries.nationality,EXCLUDED.nationality),
            profile_status=CASE WHEN investor_beneficiaries.profile_status='needs_information'
                AND EXCLUDED.profile_status='ready' THEN 'ready' ELSE investor_beneficiaries.profile_status END,
            updated_at=now()
        RETURNING id''', row['person_id'],row['full_name'],row['id_number'],row['nationality'],user.sub)
    return row, beneficiary_id


async def beneficiary_list(user):
    async with db_transaction() as conn:
        profile, _ = await _member_profile(conn,user)
        rows=await conn.fetch('''SELECT b.id::text,b.full_name,b.identity_type,b.identity_number,b.nationality,
            b.relationship,b.is_self,b.profile_status,b.updated_at,
            coalesce(jsonb_agg(jsonb_build_object('id',d.id::text,'filename',d.filename,'content_type',d.content_type,
                'created_at',d.created_at) ORDER BY d.created_at DESC) FILTER (WHERE d.id IS NOT NULL),'[]'::jsonb) documents
            FROM investor_beneficiaries b LEFT JOIN investor_dossier_documents d ON d.beneficiary_id=b.id
            WHERE b.person_id=$1 AND b.profile_status<>'inactive' GROUP BY b.id ORDER BY b.is_self DESC,b.created_at''',profile['person_id'])
    return {'beneficiaries':[dict(row) for row in rows]}


class BeneficiaryBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    beneficiary_id: Optional[str] = None
    full_name: Annotated[str,StringConstraints(strip_whitespace=True,min_length=2,max_length=150)]
    identity_type: Literal['national_id','passport']
    identity_number: Annotated[str,StringConstraints(strip_whitespace=True,min_length=2,max_length=100)]
    nationality: Annotated[str,StringConstraints(strip_whitespace=True,min_length=2,max_length=100)]
    relationship: Optional[Annotated[str,StringConstraints(strip_whitespace=True,max_length=100)]] = None


async def save_beneficiary(user, body: BeneficiaryBody):
    async with db_transaction() as conn:
        profile, self_id = await _member_profile(conn,user)
        identity=' '.join(body.identity_number.split())
        if body.beneficiary_id:
            key=_uuid(body.beneficiary_id,'Choose a valid beneficiary.')
            existing=await conn.fetchrow('''SELECT id,is_self FROM investor_beneficiaries WHERE id=$1 AND person_id=$2 FOR UPDATE''',key,profile['person_id'])
            if not existing: raise HTTPException(404,'Beneficiary record unavailable.')
            saved=await conn.fetchrow('''UPDATE investor_beneficiaries SET full_name=$3,identity_type=$4,
                identity_number=$5,nationality=$6,relationship=$7,profile_status='ready',updated_at=now()
                WHERE id=$1 AND person_id=$2 RETURNING id::text''',key,profile['person_id'],body.full_name,
                body.identity_type,identity,body.nationality,body.relationship)
        else:
            saved=await conn.fetchrow('''INSERT INTO investor_beneficiaries(person_id,full_name,identity_type,
                identity_number,nationality,relationship,is_self,profile_status,created_by)
                VALUES($1,$2,$3,$4,$5,$6,false,'ready',$7) RETURNING id::text''',profile['person_id'],
                body.full_name,body.identity_type,identity,body.nationality,body.relationship,user.sub)
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'investor.beneficiary_updated','person',$2,jsonb_build_object('self', $3::boolean))''',
            user.sub,str(profile['person_id']),saved['id']==str(self_id))
    return {'saved':True,'beneficiary_id':saved['id'],'message':'Beneficiary details saved.'}


def _validate_upload(filename, content_type, content):
    suffix=(filename or '').rsplit('.',1)[-1].lower()
    if not content or len(content)>MAX_BYTES:
        raise HTTPException(422,'Choose a file up to 10 MB.')
    if suffix=='pdf' and content.startswith(b'%PDF-'): return 'application/pdf'
    if suffix in ('jpg','jpeg') and content.startswith(b'\xff\xd8\xff'): return 'image/jpeg'
    if suffix=='png' and content.startswith(b'\x89PNG\r\n\x1a\n'): return 'image/png'
    raise HTTPException(422,'Upload a valid PDF, JPG or PNG file.')


async def upload_beneficiary_document(user, beneficiary_id: str, file: UploadFile):
    beneficiary=_uuid(beneficiary_id,'Choose a valid beneficiary.')
    content=await file.read(MAX_BYTES+1)
    media=_validate_upload(file.filename,file.content_type,content)
    name=re.sub(r'[^a-zA-Z0-9._-]','_',file.filename or 'identity-document')[-160:]
    async with db_connection() as conn:
        profile,_=await _member_profile(conn,user)
        owner=await conn.fetchval('SELECT EXISTS(SELECT 1 FROM investor_beneficiaries WHERE id=$1 AND person_id=$2 AND profile_status<>\'inactive\')',beneficiary,profile['person_id'])
        if not owner: raise HTTPException(404,'Beneficiary record unavailable.')
    key=f'investor-dossiers/{profile["person_id"]}/beneficiaries/{beneficiary}/{uuid.uuid4().hex}/{name}'
    try: await run_in_threadpool(runtime.storage.binary.put,key,content)
    except Exception: raise HTTPException(503,'The private document store is unavailable. Retry; no dossier record was created.') from None
    try:
        async with db_transaction() as conn:
            document=await conn.fetchrow('''INSERT INTO investor_dossier_documents(person_id,beneficiary_id,document_kind,
                filename,content_type,file_size_bytes,storage_key,uploaded_by)
                VALUES($1,$2,'beneficiary_identity',$3,$4,$5,$6,$7) RETURNING id::text,created_at''',
                profile['person_id'],beneficiary,name,media,len(content),key,user.sub)
            await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                VALUES($1,'investor.beneficiary_document_uploaded','person',$2,jsonb_build_object('kind','beneficiary_identity'))''',
                user.sub,str(profile['person_id']))
    except Exception:
        try: await run_in_threadpool(runtime.storage.binary.delete,key)
        except Exception: pass
        raise HTTPException(503,'The document could not be filed in the investor dossier. Retry the upload.') from None
    return {'saved':True,'document':{'id':document['id'],'filename':name,'content_type':media,'created_at':document['created_at']}}


async def upload_dossier_document(user, person_id: str, document_kind: str, file: UploadFile):
    if document_kind not in {'cessation_evidence','share_admin_mandate','other'}:
        raise HTTPException(422,'Choose an allowed dossier document category.')
    key_person=_uuid(person_id,'Choose a valid investor.')
    content=await file.read(MAX_BYTES+1)
    media=_validate_upload(file.filename,file.content_type,content)
    name=re.sub(r'[^a-zA-Z0-9._-]','_',file.filename or 'investor-document')[-160:]
    async with db_connection() as conn:
        roles=await conn.fetch('''SELECT r.role_name FROM user_roles ur JOIN roles r ON r.id=ur.role_id WHERE ur.user_id=$1''',user.sub)
        role_set={row['role_name'] for row in roles}
        if not role_set & {'admin','super_admin'}: raise HTTPException(403,'Administrator access is required.')
        if document_kind in {'cessation_evidence','share_admin_mandate'} and 'super_admin' not in role_set:
            raise HTTPException(403,'Only a Super Admin can attach cessation or delegation evidence.')
        if not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM investor_profiles WHERE person_id=$1)',key_person):
            raise HTTPException(404,'Investor profile unavailable.')
    storage_key=f'investor-dossiers/{key_person}/{document_kind}/{uuid.uuid4().hex}/{name}'
    try: await run_in_threadpool(runtime.storage.binary.put,storage_key,content)
    except Exception: raise HTTPException(503,'The private document store is unavailable. Retry; no dossier record was created.') from None
    try:
        async with db_transaction() as conn:
            doc=await conn.fetchrow('''INSERT INTO investor_dossier_documents(person_id,document_kind,filename,
                content_type,file_size_bytes,storage_key,uploaded_by)
                VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING id::text,created_at''',
                key_person,document_kind,name,media,len(content),storage_key,user.sub)
            await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                VALUES($1,'investor.dossier_document_uploaded','person',$2,jsonb_build_object('kind',$3::text,'document_id',$4::text))''',
                user.sub,str(key_person),document_kind,doc['id'])
    except Exception:
        try: await run_in_threadpool(runtime.storage.binary.delete,storage_key)
        except Exception: pass
        raise HTTPException(503,'The document could not be filed in the investor dossier. Retry the upload.') from None
    return {'saved':True,'document':{'id':doc['id'],'filename':name,'document_kind':document_kind,'created_at':doc['created_at']}}


async def read_dossier_document(user, document_id: str):
    doc_id=_uuid(document_id,'Choose a valid document.')
    async with db_connection() as conn:
        doc=await conn.fetchrow('SELECT * FROM investor_dossier_documents WHERE id=$1',doc_id)
        if not doc: raise HTTPException(404,'Dossier document unavailable.')
        roles={row['role_name'] for row in await conn.fetch('''SELECT r.role_name FROM user_roles ur JOIN roles r ON r.id=ur.role_id
            WHERE ur.user_id=$1''',user.sub)}
        owns=await conn.fetchval('''SELECT EXISTS(SELECT 1 FROM investor_profiles i
            LEFT JOIN platform.identity_mapping m ON m.person_id=i.person_id AND m.provider='stack_auth' AND m.status='verified'
            WHERE i.person_id=$1 AND (i.provider_subject=$2 OR m.subject=$2))''',doc['person_id'],user.sub)
        if not owns and not roles & {'admin','super_admin'}: raise HTTPException(403,'You cannot open this private investor document.')
    try: content=await run_in_threadpool(runtime.storage.binary.get,doc['storage_key'])
    except FileNotFoundError: raise HTTPException(404,'The document file is missing from private storage.') from None
    except Exception: raise HTTPException(503,'The document store is temporarily unavailable. Retry shortly.') from None
    return Response(content,media_type=doc['content_type'],headers={'Cache-Control':'private, no-store',
        'X-Content-Type-Options':'nosniff','Content-Disposition':f'inline; filename="{doc["filename"]}"'})
