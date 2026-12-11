from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from typing import List, Optional
from app import runtime
from app.auth import AuthorizedUser
from datetime import datetime
import asyncio
from app.libs.database import db_connection
from app.libs.data_room_links import link_opens_for_investor

router = APIRouter(prefix="/data-room/investor")

# ============= Models =============

class AccessStatusResponse(BaseModel):
    has_access: bool
    ncnda_signed: bool
    terms_signed: bool
    loi_agreed: bool
    missing_agreements: List[str]

class DocumentResponse(BaseModel):
    id: int
    category_id: Optional[int]
    category_name: Optional[str]
    document_name: str
    file_size: Optional[int]
    version: str
    description: Optional[str]
    is_required_for_license: bool

class DocumentAccessRequest(BaseModel):
    access_reason: str

class DocumentAccessResponse(BaseModel):
    file_url: str
    document_name: str
    access_logged: bool

class NCNDAResponse(BaseModel):
    version: str
    content: str
    effective_date: str

class SignAgreementRequest(BaseModel):
    agreement_version: str
    digital_signature: str

class LOIAgreementRequest(BaseModel):
    agreement_version: str
    digital_signature: str
    investor_name: str | None = None
    entity_name: str | None = None
    entity_type: str | None = None
    registration_number: str | None = None
    investment_amount: str | None = None
    investment_currency: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    investment_purpose: str | None = None

class SignAgreementResponse(BaseModel):
    success: bool
    agreement_type: str
    signed_at: str

class MyAgreementsResponse(BaseModel):
    ncnda_signed: bool
    ncnda_signed_at: Optional[str]
    terms_signed: bool
    terms_signed_at: Optional[str]
    loi_agreed: bool
    loi_agreed_at: Optional[str]
    loi_file_url: Optional[str]
    loi_status: Optional[str]

# ============= Helper Functions =============

async def check_user_has_access(user: AuthorizedUser, conn) -> dict:
    """The private catalogue follows the existing invitation and investor-role gate."""
    from app.apis.subscriptions_core import may_access_investments
    allowed = await may_access_investments(conn, user)
    return {'has_access': allowed, 'ncnda_signed': False, 'terms_signed': False,
            'loi_agreed': False, 'missing_agreements': [] if allowed else ['investor invitation']}

# ============= Access Check Endpoints =============

@router.get("/check-access")
async def check_access(user: AuthorizedUser) -> AccessStatusResponse:
    """Check if user has signed all required agreements"""
    async with db_connection() as conn:
        access_info = await check_user_has_access(user, conn)
        return AccessStatusResponse(**access_info)

# ============= Document Access Endpoints =============

@router.get("/documents")
async def list_investor_documents(user: AuthorizedUser) -> List[DocumentResponse]:
    """List available documents for investors (requires signed agreements)"""
    async with db_connection() as conn:
        # Check access first
        access_info = await check_user_has_access(user, conn)
        if not access_info['has_access']:
            raise HTTPException(
                status_code=403,
                detail=f"Access denied. Missing agreements: {', '.join(access_info['missing_agreements'])}"
            )
        
        # Get active documents
        rows = await conn.fetch("""
            SELECT d.id, d.category_id, c.category_name, d.document_name,
                   d.file_size, d.version, d.description, d.is_required_for_license,
                   d.document_group, d.file_url
            FROM data_room_documents d
            LEFT JOIN data_room_categories c ON d.category_id = c.id
            WHERE d.status = 'active' AND d.visibility='investor'
            ORDER BY d.document_group, d.is_current DESC, d.updated_at DESC
        """)
        # A newer edition with an inaccessible source must not displace a
        # working earlier edition in the investor-facing catalogue.
        visible = []
        groups = set()
        checks = await asyncio.gather(*(link_opens_for_investor(row['file_url']) for row in rows))
        for row, accessible in zip(rows, checks):
            if row['document_group'] in groups or not accessible:
                continue
            groups.add(row['document_group'])
            visible.append(row)
        
        return [
            DocumentResponse(
                id=row['id'],
                category_id=row['category_id'],
                category_name=row['category_name'],
                document_name=row['document_name'],
                file_size=row['file_size'],
                version=row['version'],
                description=row['description'],
                is_required_for_license=row['is_required_for_license']
            )
            for row in visible
        ]

@router.post("/document/{document_id}/access")
async def access_document(
    document_id: int,
    request: Request,
    access_request: DocumentAccessRequest,
    user: AuthorizedUser
) -> DocumentAccessResponse:
    """Download a document (logs access with reason)"""
    async with db_connection() as conn:
        # Check access first
        access_info = await check_user_has_access(user, conn)
        if not access_info['has_access']:
            raise HTTPException(
                status_code=403,
                detail=f"Access denied. Missing agreements: {', '.join(access_info['missing_agreements'])}"
            )
        
        # Get document
        doc = await conn.fetchrow("""
            SELECT id, document_name, file_url, status
            FROM data_room_documents
            WHERE id = $1 AND visibility='investor'
        """, document_id)
        
        if not doc or doc['status'] != 'active':
            raise HTTPException(status_code=404, detail="Document not found")
        if not await link_opens_for_investor(doc['file_url']):
            raise HTTPException(status_code=409, detail="The source link requires a separate sign-in. Ask the data-room administrator to repair its sharing settings, then retry.")
        
        # Get client IP and user agent
        client_ip = request.client.host if request.client else None
        user_agent = request.headers.get('user-agent')
        
        # Log access
        await conn.execute("""
            INSERT INTO data_room_access_logs
            (user_id, document_id, access_reason, ip_address, user_agent)
            VALUES ($1, $2, $3, $4, $5)
        """, user.sub, document_id, access_request.access_reason, client_ip, user_agent)
        
        # The access log is durable; avoid emailing administrators on every view.
        return DocumentAccessResponse(
            file_url=doc['file_url'],
            document_name=doc['document_name'],
            access_logged=True
        )


@router.get('/document/{document_id}/versions')
async def list_document_versions(document_id: int, user: AuthorizedUser) -> List[DocumentResponse]:
    """Expose earlier published versions only, with the same investor gate."""
    async with db_connection() as conn:
        if not (await check_user_has_access(user, conn))['has_access']:
            raise HTTPException(403, 'An investor invitation or role is required.')
        current = await conn.fetchrow('''SELECT document_group,file_url FROM data_room_documents
            WHERE id=$1 AND status='active' AND visibility='investor' ''', document_id)
        if not current:
            raise HTTPException(404, 'Published document not found.')
        if not await link_opens_for_investor(current['file_url']):
            raise HTTPException(409, 'The source link requires a separate sign-in. Return to the data room and open an accessible edition.')
        rows = await conn.fetch('''SELECT d.id,d.category_id,c.category_name,d.document_name,
            d.file_size,d.version,d.description,d.is_required_for_license,d.file_url
            FROM data_room_documents d LEFT JOIN data_room_categories c ON c.id=d.category_id
            WHERE d.document_group=$1 AND d.id<>$2 AND d.status='active' AND d.visibility='investor'
            ORDER BY d.updated_at DESC, d.uploaded_at DESC''', current['document_group'], document_id)
        checks = await asyncio.gather(*(link_opens_for_investor(row['file_url']) for row in rows))
        return [DocumentResponse(**{key: value for key, value in dict(row).items() if key != 'file_url'})
                for row, accessible in zip(rows, checks) if accessible]

# ============= Agreement Endpoints =============

@router.get("/agreements/ncnda/current")
async def get_current_ncnda() -> NCNDAResponse:
    """Get current NCNDA template"""
    async with db_connection() as conn:
        row = await conn.fetchrow("""
            SELECT version, content, effective_date
            FROM ncnda_templates
            WHERE is_active = TRUE
            ORDER BY effective_date DESC
            LIMIT 1
        """)
        
        if not row:
            raise HTTPException(status_code=404, detail="No active NCNDA template found")
        
        return NCNDAResponse(
            version=row['version'],
            content=row['content'],
            effective_date=row['effective_date'].isoformat()
        )

@router.post("/agreements/sign-ncnda")
async def sign_ncnda(
    request: Request,
    sign_request: SignAgreementRequest,
    user: AuthorizedUser
) -> SignAgreementResponse:
    """Sign NCNDA digitally"""
    async with db_connection() as conn:
        client_ip = request.client.host if request.client else None
        
        # Insert or update agreement
        row = await conn.fetchrow("""
            INSERT INTO investor_agreements
            (user_id, agreement_type, agreement_version, digital_signature, ip_address)
            VALUES ($1, 'ncnda', $2, $3, $4)
            ON CONFLICT (user_id, agreement_type)
            DO UPDATE SET
                agreement_version = EXCLUDED.agreement_version,
                digital_signature = EXCLUDED.digital_signature,
                signed_at = CURRENT_TIMESTAMP,
                ip_address = EXCLUDED.ip_address
            RETURNING signed_at
        """, user.sub, sign_request.agreement_version, sign_request.digital_signature, client_ip)
        
        return SignAgreementResponse(
            success=True,
            agreement_type='ncnda',
            signed_at=row['signed_at'].isoformat()
        )

@router.post("/agreements/sign-terms")
async def sign_terms(
    request: Request,
    sign_request: SignAgreementRequest,
    user: AuthorizedUser
) -> SignAgreementResponse:
    """Accept terms & conditions"""
    async with db_connection() as conn:
        client_ip = request.client.host if request.client else None
        
        row = await conn.fetchrow("""
            INSERT INTO investor_agreements
            (user_id, agreement_type, agreement_version, digital_signature, ip_address)
            VALUES ($1, 'terms', $2, $3, $4)
            ON CONFLICT (user_id, agreement_type)
            DO UPDATE SET
                agreement_version = EXCLUDED.agreement_version,
                digital_signature = EXCLUDED.digital_signature,
                signed_at = CURRENT_TIMESTAMP,
                ip_address = EXCLUDED.ip_address
            RETURNING signed_at
        """, user.sub, sign_request.agreement_version, sign_request.digital_signature, client_ip)
        
        return SignAgreementResponse(
            success=True,
            agreement_type='terms',
            signed_at=row['signed_at'].isoformat()
        )

@router.post("/agreements/agree-loi")
async def agree_to_loi(
    request: Request,
    loi_request: LOIAgreementRequest,
    user: AuthorizedUser
) -> SignAgreementResponse:
    """Agree to provide Letter of Intent with investment details"""
    async with db_connection() as conn:
        client_ip = request.client.host if request.client else None
        
        # Save LOI submission with investment details
        await conn.execute("""
            INSERT INTO letter_of_intent_submissions
            (user_id, investor_name, entity_name, entity_type, registration_number,
             investment_amount, investment_currency, contact_email, contact_phone,
             investment_purpose, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, 'pending')
            ON CONFLICT (user_id)
            DO UPDATE SET
                investor_name = EXCLUDED.investor_name,
                entity_name = EXCLUDED.entity_name,
                entity_type = EXCLUDED.entity_type,
                registration_number = EXCLUDED.registration_number,
                investment_amount = EXCLUDED.investment_amount,
                investment_currency = EXCLUDED.investment_currency,
                contact_email = EXCLUDED.contact_email,
                contact_phone = EXCLUDED.contact_phone,
                investment_purpose = EXCLUDED.investment_purpose,
                submitted_at = CURRENT_TIMESTAMP,
                status = 'pending'
        """, user.sub, loi_request.investor_name, loi_request.entity_name, 
             loi_request.entity_type, loi_request.registration_number,
             loi_request.investment_amount, loi_request.investment_currency,
             loi_request.contact_email, loi_request.contact_phone,
             loi_request.investment_purpose)
        
        # Record agreement
        row = await conn.fetchrow("""
            INSERT INTO investor_agreements
            (user_id, agreement_type, agreement_version, digital_signature, ip_address)
            VALUES ($1, 'letter_of_intent', $2, $3, $4)
            ON CONFLICT (user_id, agreement_type)
            DO UPDATE SET
                agreement_version = EXCLUDED.agreement_version,
                digital_signature = EXCLUDED.digital_signature,
                signed_at = CURRENT_TIMESTAMP,
                ip_address = EXCLUDED.ip_address
            RETURNING signed_at
        """, user.sub, loi_request.agreement_version, loi_request.digital_signature, client_ip)
        
        return SignAgreementResponse(
            success=True,
            agreement_type='letter_of_intent',
            signed_at=row['signed_at'].isoformat()
        )

@router.get("/agreements/my-status")
async def get_my_agreement_status(user: AuthorizedUser) -> MyAgreementsResponse:
    """Get user's agreement status"""
    async with db_connection() as conn:
        # Get agreements
        agreements = await conn.fetch("""
            SELECT agreement_type, signed_at
            FROM investor_agreements
            WHERE user_id = $1
        """, user.sub)
        
        agreement_dict = {row['agreement_type']: row['signed_at'] for row in agreements}
        
        # Get LOI submission if exists
        loi_submission = await conn.fetchrow("""
            SELECT file_url, status
            FROM letter_of_intent_submissions
            WHERE user_id = $1
        """, user.sub)
        
        return MyAgreementsResponse(
            ncnda_signed='ncnda' in agreement_dict,
            ncnda_signed_at=agreement_dict.get('ncnda').isoformat() if 'ncnda' in agreement_dict else None,
            terms_signed='terms' in agreement_dict,
            terms_signed_at=agreement_dict.get('terms').isoformat() if 'terms' in agreement_dict else None,
            loi_agreed='letter_of_intent' in agreement_dict,
            loi_agreed_at=agreement_dict.get('letter_of_intent').isoformat() if 'letter_of_intent' in agreement_dict else None,
            loi_file_url=loi_submission['file_url'] if loi_submission else None,
            loi_status=loi_submission['status'] if loi_submission else None
        )
