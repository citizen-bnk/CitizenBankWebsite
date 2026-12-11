"""Pre-appointment licensing collection for existing investor identities."""
import json
from html import escape
import re
import uuid
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, UploadFile, File, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, ConfigDict

from app import runtime
from app.auth import AuthorizedUser
from app.libs.database import db_connection, db_transaction
from app.libs.rbac import check_user_has_any_role
from app.libs.rbac import check_user_has_role
from app.libs.email_queue import enqueue_email
from app.libs.url_helpers import get_frontend_path

router = APIRouter(prefix='/licensing-candidates')

ANSWER_FIELDS = {
    'legal_name','nationality','date_of_birth','residential_address','identity_number',
    'professional_qualifications','employment_history','other_directorships',
    'financial_institution_interests','conflicts_of_interest','regulatory_disclosures',
    'source_of_capital','references','declaration'
}
DOCUMENT_TYPES = {
    'identity','address','cv','qualifications','interests','assets_liabilities',
    'tax_clearance','police_clearance','character_reference','bank_reference',
    'source_of_capital'
}
MAX_FILE_BYTES = 10 * 1024 * 1024
REQUIRED_BOARD_ANSWERS = {
    'legal_name','nationality','date_of_birth','residential_address','identity_number',
    'professional_qualifications','employment_history','other_directorships',
    'financial_institution_interests','conflicts_of_interest','regulatory_disclosures',
    'references','declaration'
}
REQUIRED_BOARD_DOCUMENTS = {'identity','address','cv','qualifications','tax_clearance',
                            'police_clearance','character_reference','bank_reference'}
MIGRATION = Path(__file__).resolve().parents[3] / 'migrations/licensing/001_candidates.sql'


@router.get('/setup')
async def setup_status(user: AuthorizedUser):
    if not await check_user_has_role(user.sub,'super_admin'):
        raise HTTPException(403,'Only a super administrator can check licensing setup.')
    async with db_connection() as conn:
        ready = await conn.fetchval("SELECT to_regclass('public.licensing_candidates') IS NOT NULL")
        count = await conn.fetchval('SELECT count(*) FROM licensing_positions') if ready else 0
    return {'ready':ready,'position_count':count,'source':'CD-COR-02.4 working draft'}


class SetupRequest(BaseModel):
    confirmation: str


class PositionUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str = Field(..., min_length=3, max_length=150)
    phase: str = Field(..., max_length=60)
    slots: int = Field(..., ge=1, le=100)
    reports_to: str | None = None
    functional_reports_to: str | None = None
    independent_required: bool
    status: str


@router.post('/setup')
async def setup_catalogue(body: SetupRequest, user: AuthorizedUser):
    if not await check_user_has_role(user.sub,'super_admin'):
        raise HTTPException(403,'Only a super administrator can seed licensing reference data.')
    if body.confirmation != 'SEED DRAFT LICENSING STRUCTURE':
        raise HTTPException(400,'Confirm the draft licensing structure before applying it.')
    async with db_transaction(use_admin=True) as conn:
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('citizen:licensing-structure'))")
        await conn.execute(MIGRATION.read_text(encoding='utf-8'))
        count = await conn.fetchval('SELECT count(*) FROM licensing_positions')
    return {'ready':True,'position_count':count,'source':'CD-COR-02.4 working draft'}


async def require_admin(user: AuthorizedUser):
    if not await check_user_has_any_role(user.sub, ['admin','super_admin']):
        raise HTTPException(403, 'Investor and board administration access is required.')


async def candidate_for_user(conn, candidate_id: uuid.UUID, user: AuthorizedUser):
    row = await conn.fetchrow('''SELECT c.*,p.display_name,i.provider_subject,i.contact_email,
        i.contact_status,lp.title AS position_title,lp.position_group
        FROM licensing_candidates c JOIN platform.person p ON p.id=c.person_id
        JOIN investor_profiles i ON i.person_id=c.person_id
        JOIN licensing_positions lp ON lp.code=c.position_code WHERE c.id=$1''',candidate_id)
    if not row:
        raise HTTPException(404, 'Candidate record not found.')
    if row['provider_subject'] != user.sub and not await check_user_has_any_role(user.sub,['admin','super_admin']):
        raise HTTPException(403, 'This licensing record belongs to another person.')
    return row


class DesignateRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    person_id: uuid.UUID
    position_code: str
    rationale: str = Field('', max_length=1000)


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    field_code: str
    value: str = Field(..., min_length=1, max_length=5000)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: str
    note: str = Field('', max_length=1000)


class DocumentReviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: str
    note: str = Field('', max_length=1000)


def serialize(row):
    result = dict(row)
    for key,value in result.items():
        if isinstance(value, (uuid.UUID,datetime)):
            result[key] = str(value)
    return result


@router.get('/positions')
async def list_positions(user: AuthorizedUser):
    await require_admin(user)
    async with db_connection() as conn:
        rows = await conn.fetch('''SELECT p.*,count(c.id) FILTER (WHERE c.status!='withdrawn') AS candidate_count
            FROM licensing_positions p LEFT JOIN licensing_candidates c ON c.position_code=p.code
            GROUP BY p.code ORDER BY CASE p.phase WHEN 'existing' THEN 0 WHEN 'before_submission' THEN 1 ELSE 2 END,
            CASE p.position_group WHEN 'board' THEN 0 WHEN 'committee' THEN 1 WHEN 'control' THEN 2 ELSE 3 END,p.title''')
    return {'positions':[serialize(row) for row in rows]}


@router.put('/positions/{code}')
async def update_position(code: str, body: PositionUpdate, user: AuthorizedUser):
    await require_admin(user)
    if body.status not in ('draft','approved','retired'):
        raise HTTPException(422,'Choose draft, approved or retired.')
    if body.status=='approved' and not await check_user_has_role(user.sub,'super_admin'):
        raise HTTPException(403,'Only a super administrator can approve the working structure.')
    if code in (body.reports_to,body.functional_reports_to):
        raise HTTPException(422,'A position cannot report to itself.')
    async with db_transaction() as conn:
        if not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM licensing_positions WHERE code=$1)',code):
            raise HTTPException(404,'Position not found.')
        for parent in (body.reports_to,body.functional_reports_to):
            if parent and not await conn.fetchval('SELECT EXISTS(SELECT 1 FROM licensing_positions WHERE code=$1)',parent):
                raise HTTPException(422,'Select a position from the organogram for reporting.')
        cycle=await conn.fetchval('''WITH RECURSIVE ancestors(code,reports_to,depth) AS (
            SELECT code,reports_to,0 FROM licensing_positions WHERE code=$1
            UNION ALL SELECT p.code,p.reports_to,a.depth+1 FROM licensing_positions p JOIN ancestors a ON p.code=a.reports_to
            WHERE a.depth<30) SELECT EXISTS(SELECT 1 FROM ancestors WHERE code=$2)''',body.reports_to,code) if body.reports_to else False
        if cycle:
            raise HTTPException(422,'This reporting line would create a cycle.')
        await conn.execute('''UPDATE licensing_positions SET title=$2,phase=$3,slots=$4,reports_to=$5,
            functional_reports_to=$6,independent_required=$7,status=$8,updated_at=now()
            WHERE code=$1''',code,body.title.strip(),body.phase,body.slots,body.reports_to,
            body.functional_reports_to,body.independent_required,body.status)
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'licensing.position_updated','licensing_position',$2,$3::jsonb)''',user.sub,code,
            json.dumps({'status':body.status,'reports_to':body.reports_to}))
    return {'saved':True}


@router.get('')
async def list_candidates(user: AuthorizedUser):
    await require_admin(user)
    async with db_connection() as conn:
        rows = await conn.fetch('''SELECT c.id,c.person_id,c.position_code,c.status,c.nominated_at,c.updated_at,
            p.display_name AS full_name,i.contact_email AS email,i.provider_subject AS account_id,
            lp.title AS position_title,
            (SELECT count(*) FROM licensing_candidate_answers a WHERE a.candidate_id=c.id) AS answer_count,
            (SELECT count(*) FROM licensing_candidate_documents d WHERE d.candidate_id=c.id) AS document_count
            FROM licensing_candidates c JOIN platform.person p ON p.id=c.person_id
            JOIN investor_profiles i ON i.person_id=c.person_id
            JOIN licensing_positions lp ON lp.code=c.position_code
            ORDER BY c.updated_at DESC LIMIT 500''')
    return {'candidates':[serialize(row) for row in rows]}


@router.post('')
async def designate_candidate(body: DesignateRequest, user: AuthorizedUser):
    await require_admin(user)
    candidate_id = uuid.uuid4()
    async with db_transaction() as conn:
        investor = await conn.fetchrow('''SELECT i.person_id,i.entity_type,i.contact_email,i.contact_status,i.provider_subject,
            p.display_name FROM investor_profiles i JOIN platform.person p ON p.id=i.person_id
            WHERE i.person_id=$1''',body.person_id)
        if not investor:
            raise HTTPException(404, 'Select an existing investor profile first.')
        if investor['entity_type'] != 'person':
            raise HTTPException(422, 'Select a named person for the proposed board role, not an organisation.')
        position = await conn.fetchrow("SELECT code,title,status FROM licensing_positions WHERE code=$1 AND position_group='board'",body.position_code)
        if not position or position['status']=='retired':
            raise HTTPException(422, 'Select a current board position.')
        if not investor['provider_subject'] or investor['contact_status']!='unique_email':
            raise HTTPException(409, 'Invite and activate this investor with their own verified contact email before requesting private licensing information.')
        existing = await conn.fetchval('SELECT id FROM licensing_candidates WHERE person_id=$1 AND position_code=$2',body.person_id,body.position_code)
        if existing:
            raise HTTPException(409, 'This investor is already proposed for that position. Open the existing record.')
        await conn.execute('''INSERT INTO licensing_candidates(id,person_id,position_code,rationale,nominated_by)
            VALUES($1,$2,$3,$4,$5)''',candidate_id,body.person_id,body.position_code,body.rationale.strip(),user.sub)
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'licensing.candidate_proposed','person',$2,$3::jsonb)''',user.sub,str(body.person_id),
            json.dumps({'position_code':body.position_code,'candidate_id':str(candidate_id)}))
        await enqueue_email(recipient_email=investor['contact_email'],recipient_name=investor['display_name'],
            subject='Your proposed Citizen Digital board role',
            body_html='<p>You have been proposed for the '+escape(position['title'])+' position. This is a proposal, not an appointment. Please sign in and complete your private licensing information.</p><p><a href="'+get_frontend_path('/licensing-profile')+'">Open your licensing checklist</a></p>',
            created_by=user.sub,conn=conn,dedupe_key='licensing-proposed:'+str(candidate_id))
    return {'id':str(candidate_id),'status':'proposed'}


@router.get('/mine')
async def my_candidates(user: AuthorizedUser):
    async with db_connection() as conn:
        if not await conn.fetchval("SELECT to_regclass('public.licensing_candidates') IS NOT NULL"):
            return {'candidates':[]}
        rows = await conn.fetch('''SELECT c.id,c.position_code,c.status,c.consented_at,p.title AS position_title,
            (SELECT count(*) FROM licensing_candidate_answers a WHERE a.candidate_id=c.id) AS answer_count,
            (SELECT count(*) FROM licensing_candidate_documents d WHERE d.candidate_id=c.id) AS document_count
            FROM licensing_candidates c JOIN licensing_positions p ON p.code=c.position_code
            JOIN investor_profiles i ON i.person_id=c.person_id WHERE i.provider_subject=$1
            AND c.status!='withdrawn' ORDER BY c.nominated_at DESC''',user.sub)
    return {'candidates':[serialize(row) for row in rows]}


@router.get('/{candidate_id}')
async def candidate_details(candidate_id: uuid.UUID, user: AuthorizedUser):
    async with db_connection() as conn:
        candidate = await candidate_for_user(conn,candidate_id,user)
        answers = await conn.fetch('SELECT field_code,value FROM licensing_candidate_answers WHERE candidate_id=$1',candidate_id)
        documents = await conn.fetch('''SELECT id,document_type,filename,status,uploaded_at,review_note
            FROM licensing_candidate_documents WHERE candidate_id=$1 ORDER BY uploaded_at DESC''',candidate_id)
        profile = await conn.fetchrow('''SELECT full_name,nationality,date_of_birth,street_address,id_number
            FROM user_profiles WHERE user_id=$1''',candidate['provider_subject']) if candidate['provider_subject'] else None
    answer_codes={r['field_code'] for r in answers}
    accepted_codes={r['document_type'] for r in documents if r['status']=='accepted'}
    suggested = {
        'legal_name':(profile['full_name'] if profile else None) or candidate['display_name'],
        'nationality':profile['nationality'] if profile else None,
        'date_of_birth':str(profile['date_of_birth']) if profile and profile['date_of_birth'] else None,
        'residential_address':profile['street_address'] if profile else None,
        'identity_number':profile['id_number'] if profile else None,
    }
    return {'candidate':serialize(candidate),'answers':{r['field_code']:r['value'] for r in answers},
            'documents':[serialize(r) for r in documents],
            'suggested_answers':{key:value for key,value in suggested.items() if value},
            'readiness':{'missing_answers':sorted(REQUIRED_BOARD_ANSWERS-answer_codes),
                         'missing_accepted_documents':sorted(REQUIRED_BOARD_DOCUMENTS-accepted_codes)}}


@router.post('/{candidate_id}/consent')
async def consent(candidate_id: uuid.UUID, user: AuthorizedUser):
    async with db_transaction() as conn:
        candidate = await candidate_for_user(conn,candidate_id,user)
        if candidate['provider_subject'] != user.sub:
            raise HTTPException(403,'Only the candidate can consent to collection of their personal information.')
        if candidate['status'] not in ('proposed','collecting'):
            raise HTTPException(409,'This candidate record is no longer accepting information.')
        await conn.execute('''UPDATE licensing_candidates SET consented_at=coalesce(consented_at,now()),
            status='collecting',updated_at=now() WHERE id=$1''',candidate_id)
    return {'status':'collecting'}


@router.put('/{candidate_id}/answers')
async def save_answer(candidate_id: uuid.UUID, body: AnswerRequest, user: AuthorizedUser):
    if body.field_code not in ANSWER_FIELDS:
        raise HTTPException(422,'This field is not part of the licensing checklist.')
    async with db_transaction() as conn:
        candidate = await candidate_for_user(conn,candidate_id,user)
        if candidate['provider_subject'] != user.sub:
            raise HTTPException(403,'Only the candidate can answer their personal declaration.')
        if not candidate['consented_at'] or candidate['status'] != 'collecting':
            raise HTTPException(409,'Accept the privacy notice before continuing.')
        await conn.execute('''INSERT INTO licensing_candidate_answers(candidate_id,field_code,value)
            VALUES($1,$2,$3::jsonb) ON CONFLICT(candidate_id,field_code)
            DO UPDATE SET value=excluded.value,updated_at=now()''',candidate_id,body.field_code,json.dumps(body.value.strip()))
        await conn.execute('UPDATE licensing_candidates SET updated_at=now() WHERE id=$1',candidate_id)
    return {'saved':True}


def validate_file(filename: str, content: bytes):
    ext = filename.lower().rsplit('.',1)[-1] if '.' in filename else ''
    if not content or len(content)>MAX_FILE_BYTES:
        raise HTTPException(422,'Choose a nonempty document up to 10 MB.')
    if ext=='pdf' and content.startswith(b'%PDF-'):
        return 'application/pdf'
    if ext=='png' and content.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if ext in ('jpg','jpeg') and content.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    raise HTTPException(422,'Choose a valid PDF, PNG or JPEG document.')


@router.post('/{candidate_id}/documents/{document_type}')
async def upload_document(candidate_id: uuid.UUID, document_type: str, file: UploadFile = File(...), user: AuthorizedUser = None):
    if document_type not in DOCUMENT_TYPES:
        raise HTTPException(422,'This document type is not part of the licensing checklist.')
    content = await file.read(MAX_FILE_BYTES+1)
    media = validate_file(file.filename or '',content)
    filename = re.sub(r'[^a-zA-Z0-9._-]','_',file.filename or 'evidence.pdf')[-160:]
    document_id = uuid.uuid4()
    key = f'licensing-candidates/{candidate_id}/{document_id}/{filename}'
    async with db_transaction() as conn:
        candidate = await candidate_for_user(conn,candidate_id,user)
        if candidate['provider_subject'] != user.sub or not candidate['consented_at'] or candidate['status']!='collecting':
            raise HTTPException(403,'Complete your consent step before uploading private evidence.')
        try:
            await run_in_threadpool(runtime.storage.binary.put,key,content)
        except Exception:
            raise HTTPException(503,'The document could not be stored. Retry; your previous documents are unchanged.') from None
        await conn.execute('''INSERT INTO licensing_candidate_documents
            (id,candidate_id,document_type,storage_key,filename,media_type,uploaded_by)
            VALUES($1,$2,$3,$4,$5,$6,$7)''',document_id,candidate_id,document_type,key,filename,media,user.sub)
        await conn.execute('UPDATE licensing_candidates SET updated_at=now() WHERE id=$1',candidate_id)
    return {'id':str(document_id),'status':'submitted'}


@router.get('/{candidate_id}/documents/{document_id}')
async def read_document(candidate_id: uuid.UUID, document_id: uuid.UUID, user: AuthorizedUser):
    async with db_connection() as conn:
        await candidate_for_user(conn,candidate_id,user)
        row = await conn.fetchrow('''SELECT storage_key,filename,media_type FROM licensing_candidate_documents
            WHERE id=$1 AND candidate_id=$2''',document_id,candidate_id)
    if not row:
        raise HTTPException(404,'Document not found.')
    try:
        content = await run_in_threadpool(runtime.storage.binary.get,row['storage_key'])
    except Exception:
        raise HTTPException(503,'The saved document is temporarily unavailable. Retry.') from None
    return Response(content,media_type=row['media_type'],headers={'Cache-Control':'private, no-store',
        'Content-Disposition':"inline; filename*=UTF-8''"+quote(row['filename']),'X-Content-Type-Options':'nosniff'})


@router.post('/{candidate_id}/documents/{document_id}/review')
async def review_document(candidate_id: uuid.UUID, document_id: uuid.UUID, body: DocumentReviewRequest, user: AuthorizedUser):
    await require_admin(user)
    if body.status not in ('accepted','needs_correction'):
        raise HTTPException(422,'Choose accepted or needs correction.')
    if body.status=='needs_correction' and not body.note.strip():
        raise HTTPException(422,'Explain the correction needed for the candidate.')
    async with db_transaction() as conn:
        await candidate_for_user(conn,candidate_id,user)
        updated = await conn.fetchval('''UPDATE licensing_candidate_documents
            SET status=$3,review_note=$4,reviewed_by=$5,reviewed_at=now()
            WHERE id=$1 AND candidate_id=$2 RETURNING id''',document_id,candidate_id,
            body.status,body.note.strip(),user.sub)
        if not updated:
            raise HTTPException(404,'Document not found.')
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'licensing.document_reviewed','candidate',$2,$3::jsonb)''',user.sub,str(candidate_id),
            json.dumps({'document_id':str(document_id),'status':body.status}))
    return {'status':body.status}


@router.post('/{candidate_id}/review')
async def review(candidate_id: uuid.UUID, body: ReviewRequest, user: AuthorizedUser):
    await require_admin(user)
    if body.status not in ('collecting','under_review','ready_for_decision','withdrawn'):
        raise HTTPException(422,'Choose a review status. An appointment is recorded separately.')
    async with db_transaction() as conn:
        candidate=await candidate_for_user(conn,candidate_id,user)
        if body.status=='ready_for_decision':
            answers={r['field_code'] for r in await conn.fetch('SELECT field_code FROM licensing_candidate_answers WHERE candidate_id=$1',candidate_id)}
            documents={r['document_type'] for r in await conn.fetch("SELECT document_type FROM licensing_candidate_documents WHERE candidate_id=$1 AND status='accepted'",candidate_id)}
            if not candidate['consented_at'] or REQUIRED_BOARD_ANSWERS-answers or REQUIRED_BOARD_DOCUMENTS-documents:
                raise HTTPException(409,'The candidate declaration and reviewed evidence are incomplete. Open the checklist to see what remains.')
        await conn.execute('''UPDATE licensing_candidates SET status=$2,review_note=$3,
            reviewed_by=$4,reviewed_at=now(),updated_at=now() WHERE id=$1''',
            candidate_id,body.status,body.note.strip(),user.sub)
        if body.status=='collecting' and candidate['contact_email']:
            await enqueue_email(recipient_email=candidate['contact_email'],recipient_name=candidate['display_name'],
                subject='Please update your Citizen Digital licensing information',
                body_html='<p>Your proposed board-role information needs an update.</p><p>'+escape(body.note.strip())+'</p><p><a href="'+get_frontend_path('/licensing-profile')+'">Continue your checklist</a></p>',
                created_by=user.sub,conn=conn,dedupe_key='licensing-correction:'+str(candidate_id)+':'+str(uuid.uuid4()))
        await conn.execute('''INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
            VALUES($1,'licensing.candidate_reviewed','candidate',$2,$3::jsonb)''',user.sub,str(candidate_id),
            json.dumps({'status':body.status}))
    return {'status':body.status}
