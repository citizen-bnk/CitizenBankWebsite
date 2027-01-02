"""Platform endpoints: public signing keys, who am I, which services can I open, and handoff to banking.

Mounted at /api/platform. The router is listed with disableAuth in routers.json because the key
endpoint must be public; every other endpoint requires a signed-in user through AuthorizedUser.
"""
import os
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import quote

import asyncpg
from fastapi import APIRouter, HTTPException, Response, Request, BackgroundTasks, UploadFile, File, Form
from pydantic import BaseModel

from app.auth import AuthorizedUser
from app.libs import platform_tokens as tokens
from app.libs.demo_seed import ACCOUNTS as DEMO_ACCOUNTS
from app.libs.database import db_connection
from app.libs.platform_people import ensure_person
from app.libs.basic_profile import ensure_basic_profile
from app.libs.institutional_roles import sync_institutional_role
from .profile_service import profile_service

router = APIRouter(prefix="/platform")


class InvestorSignatureBody(BaseModel):
    image: str


class PrepareSafeBody(BaseModel):
    subscription_id: str
    revise: bool = False


class AuthorizeSafeBody(BaseModel):
    document_sha256: str
    authorize: bool


class AuthorizeSigningPackBody(BaseModel):
    safe_sha256: str
    certificate_sha256: str
    authorize: bool


class IndependentTesterFeedback(BaseModel):
    tester_name: str | None = None
    tester_email: str | None = None
    platform: str
    tester_type: str = 'independent'
    feedback: str
    ai_prompt: str | None = None
    ai_response: str | None = None
    ai_success: bool | None = None
    evidence_url: str | None = None
    consent: bool


async def _ensure_tester_feedback_schema(conn):
    await conn.execute('''CREATE TABLE IF NOT EXISTS independent_tester_feedback (
        id BIGSERIAL PRIMARY KEY, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        tester_name TEXT, tester_email TEXT, platform TEXT NOT NULL, tester_type TEXT NOT NULL DEFAULT 'independent',
        feedback TEXT NOT NULL, ai_prompt TEXT, ai_response TEXT, ai_success BOOLEAN, evidence_url TEXT,
        consent BOOLEAN NOT NULL, source_ip TEXT)''')

@router.get('/signing-packs/{pack_id}')
async def get_signing_pack(pack_id: str, user: AuthorizedUser):
    from app.libs.investor_signing_packs import pack_details
    return await pack_details(user,pack_id)

@router.get('/signing-packs/{pack_id}/{kind}')
async def get_signing_pack_pdf(pack_id: str, kind: str, user: AuthorizedUser):
    from app.libs.investor_signing_packs import pack_pdf
    return await pack_pdf(user,pack_id,kind)

@router.post('/signing-packs/{pack_id}/sign')
async def sign_signing_pack(pack_id: str, body: AuthorizeSigningPackBody, user: AuthorizedUser):
    from app.libs.investor_signing_packs import sign_pack
    return await sign_pack(user,pack_id,body.safe_sha256,body.certificate_sha256,body.authorize)

@router.get('/investor-signature')
async def get_investor_signature_status(user: AuthorizedUser):
    from app.libs.investor_safe_documents import signature_status
    return await signature_status(user.sub)


@router.put('/investor-signature')
async def put_investor_signature(body: InvestorSignatureBody, user: AuthorizedUser):
    from app.libs.investor_safe_documents import save_signature
    return await save_signature(user.sub, body.image)


@router.get('/investor-signature/image')
async def get_investor_signature_image(user: AuthorizedUser):
    from app.libs.investor_safe_documents import signature_preview
    return await signature_preview(user.sub)


@router.get('/investor-safe-documents')
async def get_investor_safe_documents(user: AuthorizedUser):
    from app.libs.investor_safe_documents import document_list
    return await document_list(user.sub)


@router.post('/investor-safe-documents')
async def prepare_investor_safe_document(body: PrepareSafeBody, user: AuthorizedUser):
    from app.libs.investor_safe_documents import prepare
    return await prepare(user.sub, body.subscription_id, body.revise)


@router.get('/investor-safe-documents/{document_id}')
async def view_investor_safe_document(document_id: str, user: AuthorizedUser):
    from app.libs.investor_safe_documents import view_document
    return await view_document(user.sub, document_id)


@router.post('/investor-safe-documents/{document_id}/sign')
async def authorize_investor_safe_document(document_id: str, body: AuthorizeSafeBody, user: AuthorizedUser):
    from app.libs.investor_safe_documents import sign_document
    return await sign_document(user.sub, document_id, body.document_sha256, body.authorize)


@router.get('/email-delivery')
async def platform_email_delivery(user: AuthorizedUser, message_id: str | None = None):
    from .email_diagnostics import email_diagnostics
    from fastapi.responses import JSONResponse
    return JSONResponse(await email_diagnostics(user, message_id), headers={'Cache-Control': 'private, no-store'})


@router.get('/investment-funding')
async def canonical_investment_funding(request: Request):
    from .investment_funding import investment_funding
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse
    return JSONResponse(jsonable_encoder(await investment_funding(request)),headers={'Cache-Control':'private, no-store'})


@router.api_route("/profile-service", methods=["GET", "PATCH"])
async def platform_profile_service(request: Request) -> dict:
    return await profile_service(request)

@router.api_route("/subject-service", methods=["GET", "PATCH"])
async def platform_subject_service(request: Request) -> dict:
    """Private shared profile lookup by verified provider subject."""
    return await profile_service(request, by_subject=True)


@router.post("/identity-service")
async def platform_identity_service(request: Request) -> dict:
    from .profile_service import link_identity
    return await link_identity(request)


@router.post("/hub-operations")
async def hub_operations(request: Request):
    """Narrow private bridge for the Hub's canonical administration workspace."""
    from .hub_operations import dispatch
    return await dispatch(request)


@router.post('/testing-feedback')
async def submit_testing_feedback(body: IndependentTesterFeedback):
    if not body.consent:
        raise HTTPException(422, 'Consent is required before submitting tester feedback.')
    if body.tester_type not in {'independent','internal','investor','board','other'}:
        raise HTTPException(422, 'Invalid tester type.')
    async with db_connection() as conn:
        await _ensure_tester_feedback_schema(conn)
        row = await conn.fetchrow('''INSERT INTO independent_tester_feedback
            (tester_name,tester_email,platform,tester_type,feedback,ai_prompt,ai_response,ai_success,evidence_url,consent)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,TRUE) RETURNING id,created_at''',
            body.tester_name.strip() if body.tester_name else None,
            body.tester_email.strip().lower() if body.tester_email else None,
            body.platform.strip(), body.tester_type, body.feedback.strip(),
            body.ai_prompt.strip() if body.ai_prompt else None,
            body.ai_response.strip() if body.ai_response else None, body.ai_success,
            body.evidence_url.strip() if body.evidence_url else None)
    return {'success': True, 'feedback_id': row['id'], 'received_at': row['created_at'].isoformat()}


@router.get('/testing-report')
async def testing_report(user: AuthorizedUser):
    from app.libs.rbac import check_user_has_any_role
    if not await check_user_has_any_role(user.sub, ['super_admin','admin','back_office']):
        raise HTTPException(403, 'Administrator access is required.')
    async with db_connection(use_admin=True) as conn:
        await _ensure_tester_feedback_schema(conn)
        totals = await conn.fetchrow('''SELECT COUNT(*) AS total_feedback,
            COUNT(*) FILTER (WHERE tester_type='independent') AS independent_testers,
            COUNT(*) FILTER (WHERE ai_success=TRUE) AS successful_ai_interactions,
            COUNT(*) FILTER (WHERE ai_success=FALSE) AS failed_ai_interactions,
            COUNT(DISTINCT NULLIF(lower(trim(tester_email)),'')) AS identified_testers,
            MIN(created_at) AS first_recorded_at, MAX(created_at) AS last_recorded_at
            FROM independent_tester_feedback''')
        platforms = await conn.fetch('''SELECT platform,COUNT(*) AS feedback_count,
            COUNT(*) FILTER (WHERE ai_success=TRUE) AS successful_ai_interactions
            FROM independent_tester_feedback GROUP BY platform ORDER BY feedback_count DESC,platform''')
        feedback = await conn.fetch('''SELECT id,created_at,tester_name,tester_type,platform,feedback,ai_success,evidence_url
            FROM independent_tester_feedback ORDER BY created_at DESC LIMIT 200''')
        company = await conn.fetchrow('''SELECT COUNT(*) AS total_accounts,
            COUNT(*) FILTER (WHERE COALESCE(NULLIF(trim(full_name),''),'')<>'') AS named_accounts,
            COUNT(*) FILTER (WHERE COALESCE(email_verified,FALSE)) AS verified_emails FROM user_profiles''')
        try:
            reminder_rows = await conn.fetch('''SELECT f.workflow_key,f.investor_email,
                s.full_name,s.subscription_id,s.total_amount,s.amount_paid,s.payment_status,
                f.stage,f.payment_reminders_sent,f.invitation_reminders_sent,f.last_sent_at,
                f.next_action_at,f.communication_paused,
                COUNT(e.id) FILTER (WHERE e.event_type='payment_reminder') AS reminder_events,
                COUNT(e.id) FILTER (WHERE e.event_type='payment_reminder' AND e.delivery_status IN ('sent','delivered')) AS reminder_events_sent
                FROM investor_followup_state f
                LEFT JOIN share_subscriptions s ON s.subscription_id=f.subscription_id
                LEFT JOIN investor_followup_events e ON e.workflow_key=f.workflow_key
                WHERE f.subscription_id IS NOT NULL
                GROUP BY f.workflow_key,f.investor_email,s.full_name,s.subscription_id,s.total_amount,
                    s.amount_paid,s.payment_status,f.stage,f.payment_reminders_sent,f.invitation_reminders_sent,
                    f.last_sent_at,f.next_action_at,f.communication_paused
                ORDER BY f.updated_at DESC LIMIT 500''')
        except asyncpg.UndefinedTableError:
            reminder_rows = []
        try:
            historical = await conn.fetchrow('''SELECT
                (SELECT COUNT(*) FROM platform.audit_log) AS audit_events,
                (SELECT COUNT(*) FROM platform.audit_log WHERE action ILIKE '%ai%' OR action ILIKE '%chat%') AS ai_audit_events,
                (SELECT COUNT(*) FROM investor_chat_messages) AS ai_chat_messages,
                (SELECT COUNT(*) FROM investor_chat_messages WHERE role='assistant') AS ai_assistant_responses''')
        except asyncpg.UndefinedTableError:
            historical = {'audit_events': 0, 'ai_audit_events': 0, 'ai_chat_messages': 0, 'ai_assistant_responses': 0}
    return {'generated_at': datetime.now(timezone.utc).isoformat(),
        'evidence_policy':'Counts include only consented tester submissions. Successful AI interactions are never inferred from failed logs.',
        'company_fields':dict(company),'testing':dict(totals),'platforms':[dict(r) for r in platforms],
        'feedback':[dict(r) for r in feedback], 'historical_interactions':dict(historical),
        'investment_reminders': [dict(r) for r in reminder_rows],
        'reminder_policy': 'Read-only status. No reminder email is sent by this report.'}


@router.post("/investor-administration")
async def website_investor_administration(request: Request, user: AuthorizedUser):
    from .hub_operations import dispatch
    result = await dispatch(request, website_user=user)
    if isinstance(result, Response):
        return result
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse
    return JSONResponse(jsonable_encoder(result), headers={'Cache-Control': 'private, no-store'})


@router.get('/account-dormancy')
async def account_dormancy_status(user: AuthorizedUser):
    from app.libs.account_dormancy import status
    from fastapi.responses import JSONResponse
    from fastapi.encoders import jsonable_encoder
    return JSONResponse(jsonable_encoder(await status(user.sub)),headers={'Cache-Control':'private, no-store'})


@router.post('/account-dormancy')
async def account_dormancy_request(body: dict,user: AuthorizedUser):
    from app.libs.account_dormancy import request_reactivation
    return await request_reactivation(user.sub,body)


@router.get('/investment-arrangements')
async def my_payment_arrangements(user: AuthorizedUser):
    from app.libs.payment_arrangements import investor_cases
    return await investor_cases(user.sub)


@router.get('/investment-arrangements/{case_id}/documents/{kind}')
async def my_arrangement_document(case_id: str, kind: str, user: AuthorizedUser):
    from app.libs.payment_arrangements import read_document
    return await read_document(user.sub,case_id,kind)


@router.post('/investment-arrangements/sign')
async def sign_payment_arrangement(body: dict, user: AuthorizedUser):
    from app.libs.payment_arrangements import sign_agreement
    return await sign_agreement(user.sub,body)


@router.get('/my-beneficiaries')
async def my_investor_beneficiaries(user: AuthorizedUser):
    from .investor_records import beneficiary_list
    from fastapi.responses import JSONResponse
    return JSONResponse(await beneficiary_list(user),headers={'Cache-Control':'private, no-store'})


@router.post('/my-beneficiaries')
async def save_my_investor_beneficiary(body: dict, user: AuthorizedUser):
    from .investor_records import BeneficiaryBody, save_beneficiary
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse
    return JSONResponse(jsonable_encoder(await save_beneficiary(user,BeneficiaryBody.model_validate(body))),
        headers={'Cache-Control':'private, no-store'})


@router.post('/my-beneficiaries/{beneficiary_id}/documents')
async def upload_my_beneficiary_document(user: AuthorizedUser, beneficiary_id: str, file: UploadFile = File(...)):
    from .investor_records import upload_beneficiary_document
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse
    return JSONResponse(jsonable_encoder(await upload_beneficiary_document(user,beneficiary_id,file)),
        headers={'Cache-Control':'private, no-store'})


@router.post('/investor-dossier-documents')
async def upload_investor_dossier_document(user: AuthorizedUser, person_id: str = Form(...),
        document_kind: str = Form(...), file: UploadFile = File(...)):
    from .investor_records import upload_dossier_document
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse
    return JSONResponse(jsonable_encoder(await upload_dossier_document(user,person_id,document_kind,file)),
        headers={'Cache-Control':'private, no-store'})


@router.get('/investor-dossier-documents/{document_id}')
async def get_investor_dossier_document(document_id: str, user: AuthorizedUser):
    from .investor_records import read_dossier_document
    return await read_dossier_document(user,document_id)


@router.post("/invitation-onboarding")
async def platform_invitation_onboarding(request: Request):
    from app.libs.invitation_onboarding import onboarding
    return await onboarding(request)


# service id -> (display name, env var holding its base URL, audience for handoff, roles that may enter)
SERVICES: dict[str, dict] = {
    "hub": {
        "name": "Citizen Hub", "url_env": "HUB_URL", "audience": None,
        "roles": {"staff", "back_office", "admin", "super_admin"},
    },
    "banking": {
        "name": "Internet Banking", "url_env": "BANKING_URL", "audience": "banking", "roles": None,
    },
    "app": {
        "name": "Citizen Bank App", "url_env": "APP_URL", "audience": "app", "roles": None,
    },
}


def safe_next_path(value: str | None) -> str:
    """Only a relative path on the destination host is allowed; anything else becomes '/'."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return "/"
    return value


def _service_url(service_id: str) -> str | None:
    value = os.environ.get(SERVICES[service_id]["url_env"], "").strip().rstrip("/")
    return value or None


def _demo_mode() -> bool:
    return os.environ.get("DEMO_MODE", "").strip().lower() in ("1", "true", "yes")


class PlatformConfig(BaseModel):
    demo_mode: bool


class DemoAccountInfo(BaseModel):
    key: str
    email: str
    roles: list[str]
    description: str


class DemoAccountsResponse(BaseModel):
    accounts: list[DemoAccountInfo]
    password: str | None


class MeResponse(BaseModel):
    person_id: str
    display_name: str | None
    email: str | None
    roles: list[str]
    demo_mode: bool


class ServiceInfo(BaseModel):
    id: str
    name: str
    url: str | None
    eligible: bool
    reason: str | None = None


class HandoffRequest(BaseModel):
    audience: Literal["banking", "app"]
    next: str | None = "/"


class HandoffResponse(BaseModel):
    url: str
    expires_in: int


async def _person_for(user, request: Request | None = None) -> dict:
    try:
        if request is not None:
            await sync_institutional_role(request, user)
        async with db_connection() as conn:
            await ensure_basic_profile(conn, user.sub, user.email, user.name)
            person = await ensure_person(conn, user.sub)
            # Stack Auth may create an identity before the optional profile form.
            # The verified identity-provider address must still be available to Core.
            if user.email and person["email"] != user.email.strip().lower():
                email = user.email.strip().lower()
                await conn.execute(
                    "UPDATE platform.person SET primary_email=$2, updated_at=now() WHERE id=$1",
                    person["person_id"], email,
                )
                person["email"] = email
            return person
    except asyncpg.UndefinedTableError:
        raise HTTPException(status_code=503, detail="The platform schema is not installed yet") from None


@router.get("/jwks.json")
async def platform_jwks(response: Response) -> dict:
    """Public keys used to verify handoff tokens."""
    try:
        doc = tokens.jwks()
    except tokens.PlatformKeyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    response.headers["Cache-Control"] = "public, max-age=300"
    return doc


@router.get("/config")
async def platform_config() -> PlatformConfig:
    """Public. Lets the browser app know whether this is the demonstration environment (to show its banner)."""
    return PlatformConfig(demo_mode=_demo_mode())


@router.get("/demo-accounts")
async def platform_demo_accounts() -> DemoAccountsResponse:
    """Public, demonstration environment only: the seven demo accounts and the shared demo password.

    The password is shown on purpose, because the demo is open to anyone; it comes only from DEMO_PASSWORD_DISPLAY,
    which the operator sets to the password chosen in the demo Stack Auth project. Anywhere else this is a 404.
    """
    if not _demo_mode():
        raise HTTPException(status_code=404, detail="Not found")
    return DemoAccountsResponse(
        accounts=[DemoAccountInfo(key=a.key, email=a.email, roles=list(a.roles), description=a.description)
                  for a in DEMO_ACCOUNTS],
        password=os.environ.get("DEMO_PASSWORD_DISPLAY", "").strip() or None,
    )


@router.get("/me")
async def platform_me(user: AuthorizedUser, request: Request = None) -> MeResponse:
    person = await _person_for(user, request)
    return MeResponse(
        person_id=person["person_id"],
        display_name=person["display_name"] or user.name,
        email=person["email"] or user.email,
        roles=person["roles"],
        demo_mode=_demo_mode(),
    )


@router.get("/services")
async def platform_services(user: AuthorizedUser, request: Request = None) -> list[ServiceInfo]:
    person = await _person_for(user, request)
    held = set(person["roles"])
    out = []
    for sid, svc in SERVICES.items():
        url = _service_url(sid)
        if not url:
            out.append(ServiceInfo(id=sid, name=svc["name"], url=None, eligible=False, reason="Not available yet"))
        elif svc["roles"] is not None and not held & svc["roles"]:
            out.append(ServiceInfo(id=sid, name=svc["name"], url=url, eligible=False,
                                   reason="Your account does not include this service"))
        else:
            out.append(ServiceInfo(id=sid, name=svc["name"], url=url, eligible=True))
    return out


@router.post("/handoff")
async def platform_handoff(body: HandoffRequest, user: AuthorizedUser, response: Response, request: Request = None) -> HandoffResponse:
    """Start a session on a banking host: returns a URL carrying a one-time, 60-second signed token."""
    service_id = body.audience
    base = _service_url(service_id)
    if not base:
        raise HTTPException(status_code=503, detail=f"{SERVICES[service_id]['name']} is not configured")
    person = await _person_for(user)
    if SERVICES[service_id]["roles"] is not None and not set(person["roles"]) & SERVICES[service_id]["roles"]:
        raise HTTPException(status_code=403, detail=f"Your account does not include {SERVICES[service_id]['name']}")
    try:
        token = tokens.issue_handoff_token(
            person_id=person["person_id"],
            audience=body.audience,
            roles=person["roles"],
            name=person["display_name"] or user.name,
            email=person["email"] or user.email,
        )
    except tokens.PlatformKeyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    async with db_connection() as conn:
        await conn.execute(
            """INSERT INTO platform.audit_log (actor, action, target_type, target_id, detail)
               VALUES ($1, 'handoff_issued', 'service', $2, '{}'::jsonb)""",
            user.sub, service_id,
        )
    response.headers["Cache-Control"] = "no-store"
    return HandoffResponse(
        url=f"{base}/sso?code={token}&next={quote(safe_next_path(body.next), safe='/')}",
        expires_in=tokens.HANDOFF_TTL_SECONDS,
    )

@router.post('/banking-notification')
async def banking_notification(request: Request,background_tasks: BackgroundTasks):
    import json
    from .profile_service import verify_profile_proof
    from app.libs.banking_notifications import BankingNotice,queue_notice
    from app.libs.email_queue import process_email_queue
    body=await request.body()
    if len(body)>16000:
        raise HTTPException(413,'Notification too large.')
    person_id=verify_profile_proof(request.headers.get('x-citizen-profile-token',''),'POST',body,
        os.environ.get('PROFILE_SERVICE_SECRET',''),purpose='banking-notification')
    notice=BankingNotice.model_validate_json(body)
    result=await queue_notice(notice,person_id)
    background_tasks.add_task(process_email_queue,batch_size=5)
    return result
