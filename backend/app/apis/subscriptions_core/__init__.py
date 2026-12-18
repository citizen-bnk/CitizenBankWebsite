"""Core subscription management endpoints - availability, create, list, details."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from decimal import Decimal
from datetime import datetime
import uuid
import hashlib
import json
from app.auth import AuthorizedUser
from app.libs.database import db_connection, db_transaction
from app.libs.subscription_models import (
    SubscriptionRequest,
    SubscriptionResponse,
    SubscriptionStatus,
    ShareAvailability,
    SubscriptionSummary,
    SubscriptionConfig,
)
from app.libs.subscription_core import get_share_availability_data
from app.libs.email_queue import enqueue_email
from app.libs.email_templates import create_payment_instructions_email
from app.libs.profile_completion_reminders import schedule_profile_completion_reminder
from app.libs.rbac import check_user_has_any_role
from app.libs.basic_profile import ensure_basic_profile
from app.libs.share_promotions import active_promotion, effective_price

router = APIRouter(prefix="/subscriptions/core")


async def may_access_investments(conn, user: AuthorizedUser, invite_token: str | None = None) -> bool:
    """Only invited people, existing investors and operations staff enter private investment flows."""
    privileged = await conn.fetchval(
        """SELECT EXISTS (
             SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id
             WHERE ur.user_id=$1 AND r.role_name IN
               ('investor','shareholder','board_member','staff','back_office','admin','super_admin')
           )""", user.sub,
    )
    if privileged:
        return True
    email = (user.email or "").strip().lower()
    if not email:
        return False
    existing = await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM share_subscriptions
           WHERE lower(email)=$1 AND status!='cancelled' AND (user_id=$2 OR user_id IS NULL))""",
        email, user.sub,
    )
    if existing:
        return True
    # A verified invited member can return from the home page without retaining
    # a bearer invitation URL in browser storage. Never expose other invitees.
    if getattr(user, 'email_verified', False) and await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM invitations WHERE lower(email)=$1
           AND invitation_type='investor' AND status IN ('pending','sent','accepted')
           AND (status='accepted' OR expires_at>now())
           AND share_class_offered IN ('Class B','Class B - Ordinary Shares'))""", email,
    ):
        return True
    if not invite_token or len(invite_token) > 128 or not all(c.isalnum() or c in "_-" for c in invite_token):
        return False
    return bool(await conn.fetchval(
        """SELECT EXISTS (SELECT 1 FROM invitations WHERE lower(email)=$1
           AND invitation_type='investor' AND status IN ('pending','sent','accepted')
           AND (status='accepted' OR expires_at>now())
           AND share_class_offered IN ('Class B', 'Class B - Ordinary Shares')
           AND (tracking_token=$2 OR token::text=$2))""", email, invite_token,
    ))


@router.get("/access")
async def investment_access(user: AuthorizedUser, invite: str | None = None) -> dict[str, bool]:
    async with db_connection() as conn:
        return {"eligible": await may_access_investments(conn, user, invite)}


class SubscriptionListItem(BaseModel):
    """Individual subscription item for list view"""
    subscription_id: str
    full_name: str
    email: str
    num_shares: int | None
    total_amount: float
    amount_paid: float
    payment_method: str
    status: str
    payment_status: str
    created_at: str
    payment_proof_path: str | None
    payment_proof_verified: bool | None
    payment_proof_verified_at: str | None
    payment_proof_verified_by: str | None
    payment_proof_uploaded_at: str | None


class SubscriptionListResponse(BaseModel):
    """Response for list all subscriptions"""
    total_subscriptions: int
    subscriptions: list[SubscriptionListItem]


def validate_subscription_minimum(num_shares: int, minimum: int, existing_investor: bool) -> None:
    """The new-investor minimum does not prevent an existing investor's top-up."""
    if num_shares < 1 or (not existing_investor and num_shares < minimum):
        raise HTTPException(
            status_code=400,
            detail=("Choose at least one reference share for a top-up." if existing_investor
                    else f"A first subscription requires at least {minimum:,} reference shares."),
        )


@router.get("/availability")
async def core_get_share_availability(user: AuthorizedUser, invite: str | None = None) -> ShareAvailability:
    """
    Get current share availability and fundraising progress.
    Shows real-time data on available shares and amount raised.
    """
    async with db_connection() as conn:
        if not await may_access_investments(conn, user, invite):
            raise HTTPException(status_code=403, detail='Investment access requires an invitation.')
        availability = await get_share_availability_data(conn)
        promotion = await active_promotion(conn, user.sub, user.email)
        if promotion:
            availability.price_per_share = effective_price(availability.price_per_share, promotion)
            availability.promotion_title = promotion['title']
            availability.promotion_ends_at = promotion['ends_at']
        return availability


@router.post("/subscribe")
async def core_create_subscription(request: SubscriptionRequest, user: AuthorizedUser) -> SubscriptionResponse:
    """
    Submit a share subscription application.
    Validates availability and creates subscription record.
    Stores currency used and exchange rate at time of purchase.
    """
    async with db_transaction() as conn:
        fingerprint=hashlib.sha256(json.dumps(request.model_dump(exclude={'idempotency_key','tracking_token'},mode='json'),sort_keys=True).encode()).hexdigest()
        if request.idempotency_key:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))",user.sub+':'+request.idempotency_key)
            previous=await conn.fetchrow('SELECT * FROM share_subscriptions WHERE submission_actor=$1 AND idempotency_key=$2',user.sub,request.idempotency_key)
            if previous:
                if previous['request_fingerprint']!=fingerprint:
                    raise HTTPException(409,'This submission key belongs to different details. Refresh before creating another subscription.')
                months=int(previous['installment_plan'].split('-')[0]) if previous['installment_plan'] else None
                return SubscriptionResponse(subscription_id=previous['subscription_id'],full_name=previous['full_name'],
                    num_shares=previous['num_shares'],total_amount=previous['total_amount'],payment_method=previous['payment_method'],
                    installment_plan=previous['installment_plan'],monthly_payment=previous['total_amount']/months if months else None,
                    status=previous['status'],created_at=previous['created_at'])
        if not await may_access_investments(conn, user, request.tracking_token):
            raise HTTPException(status_code=403, detail="Investment access requires an invitation.")
        # Lock the offer row so simultaneous subscriptions cannot reserve the same units.
        offer_class = await conn.fetchrow("""
            SELECT class_name, price_per_share, min_shares, shares_on_offer, shares_issued
            FROM share_classes WHERE is_active = true AND class_name = 'Class B'
            LIMIT 1 FOR UPDATE
        """)
        if not offer_class:
            raise HTTPException(status_code=503, detail="SHARE_OFFER_UNAVAILABLE")
        availability = await get_share_availability_data(conn)
        if Decimal(str(offer_class['price_per_share'])) != availability.price_per_share:
            raise HTTPException(status_code=503, detail="SHARE_PRICE_RECONCILIATION_REQUIRED")
        promotion = await active_promotion(conn, user.sub, user.email)
        effective_share_price = effective_price(offer_class['price_per_share'], promotion)
        reserved = await conn.fetchval("""
            SELECT COALESCE(SUM(num_shares), 0) FROM share_subscriptions
            WHERE share_class = $1 AND status IN ('pending', 'active', 'partial')
        """, offer_class['class_name'])
        class_remaining = offer_class['shares_on_offer'] - offer_class['shares_issued'] - reserved
        if request.num_shares > class_remaining:
            raise HTTPException(status_code=400, detail="The selected share class has insufficient availability.")
        
        if request.num_shares > availability.remaining:
            print(f"❌ Validation failed: Requested {request.num_shares} shares but only {availability.remaining} remaining")
            raise HTTPException(
                status_code=400,
                detail=f"Only {availability.remaining:,} shares remaining. Requested {request.num_shares:,}."
            )
        
        # Only the signed-in investor may use this route. Admins use create-on-behalf.
        await ensure_basic_profile(conn, user.sub, user.email, user.name)
        profile = await conn.fetchrow(
            "SELECT email FROM user_profiles WHERE user_id = $1", user.sub
        )
        if not profile or not profile['email'] or profile['email'].casefold() != request.email.casefold():
            raise HTTPException(status_code=403, detail="Use the email on your investor profile to subscribe.")

        # An existing investor may make a separate top-up subscription.
        existing = await conn.fetchrow(
            """SELECT user_id FROM share_subscriptions
               WHERE lower(email) = lower($1) AND status != 'cancelled'
               ORDER BY created_at DESC LIMIT 1""",
            request.email,
        )
        if existing and existing['user_id'] not in (None, user.sub):
            raise HTTPException(status_code=409, detail="This investor record belongs to another account. Contact an administrator.")
        validate_subscription_minimum(request.num_shares, offer_class['min_shares'], bool(existing))
        
        # Generate subscription ID
        subscription_id = f"SUB-{datetime.now().strftime('%Y%m%d')}-{str(uuid.uuid4())[:8].upper()}"
        
        # Fix the offer price at submission so later promotions never reprice an old subscription.
        total_amount_lsl = Decimal(str(request.num_shares)) * effective_share_price
        monthly_payment = None
        
        if request.payment_method == 'installment' and request.installment_plan:
            months = int(request.installment_plan.split('-')[0])
            monthly_payment = total_amount_lsl / months
        
        # Get purchase currency from request (default to LSL)
        purchase_currency = getattr(request, 'purchase_currency', 'ZAR') or 'ZAR'
        if purchase_currency != 'ZAR':
            raise HTTPException(status_code=422, detail='Class B subscriptions are currently priced and payable in ZAR.')
        
        # The approved offer and payment are ZAR. No FX lookup or fallback.
        purchase_exchange_rate = Decimal('1')
        amount_in_purchase_currency = total_amount_lsl

        # Insert subscription with user_id and currency tracking
        await conn.execute("""
            INSERT INTO share_subscriptions (
                subscription_id, user_id, full_name, email, phone, id_number,
                num_shares, share_class, total_amount, payment_method, installment_plan, status,
                purchase_currency, purchase_exchange_rate, amount_in_purchase_currency,
                price_per_share, promotion_id, idempotency_key, request_fingerprint, submission_actor
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, $20)
        """, subscription_id, user.sub, request.full_name, request.email, request.phone,
            request.id_number, request.num_shares, offer_class['class_name'], float(total_amount_lsl),
            request.payment_method, request.installment_plan, 'pending',
            purchase_currency, purchase_exchange_rate, amount_in_purchase_currency,
            effective_share_price, promotion['id'] if promotion else None, request.idempotency_key, fingerprint, user.sub)

        from app.libs.unified_profiles import link_subscription_profile
        await link_subscription_profile(conn, subscription_id, user.sub, full_name=request.full_name,
                                        phone=request.phone, id_number=request.id_number)
        
        from app.libs.investor_references import allocate_reference
        document_reference = await allocate_reference(conn,subscription_id)
        print(f"✅ New subscription created: {subscription_id} - {request.full_name} - {request.num_shares:,} shares - {purchase_currency}")
        
        # Commit the message with the subscription; a durable worker sends it later.
        email_html = await create_payment_instructions_email(
            recipient_name=request.full_name,subscription_id=subscription_id,num_shares=request.num_shares,
            total_amount=float(total_amount_lsl),currency='ZAR',payment_method=request.payment_method,
            installment_plan=request.installment_plan,monthly_payment=float(monthly_payment) if monthly_payment else None)
        await enqueue_email(recipient_email=request.email,recipient_name=request.full_name,
            subject=f'Subscription confirmation - {subscription_id}',body_html=email_html,
            recipient_id=user.sub,created_by=user.sub,priority='high',conn=conn,
            dedupe_key=f'subscription:{subscription_id}:created',communication_scope='investor')
        from app.libs.subscription_admin_notifications import notify_subscription_super_admins
        await notify_subscription_super_admins(conn, subscription_id=subscription_id,
            investor_name=request.full_name, share_class=offer_class['class_name'],
            num_shares=request.num_shares, total_amount=total_amount_lsl)

        # Optional reminders use a savepoint so missing optional infrastructure
        # cannot poison the financial transaction.
        try:
            async with conn.transaction():
                await schedule_profile_completion_reminder(conn,user.sub,subscription_id,request.email,request.full_name,24)
        except Exception:
            pass

        display_amount = Decimal(str(amount_in_purchase_currency)) if amount_in_purchase_currency else total_amount_lsl
        
        return SubscriptionResponse(
            subscription_id=subscription_id,
            full_name=request.full_name,
            num_shares=request.num_shares,
            total_amount=display_amount,
            payment_method=request.payment_method,
            installment_plan=request.installment_plan,
            monthly_payment=monthly_payment,
            status='pending',
            created_at=datetime.now()
        )


@router.get("/subscription/{subscription_id}")
async def core_get_subscription_status(subscription_id: str, user: AuthorizedUser) -> SubscriptionStatus:
    """
    Get the current status of a subscription.
    Shows payment progress and remaining balance.
    """
    async with db_connection() as conn:
        subscription = await conn.fetchrow("""
            SELECT subscription_id, user_id, full_name, email, num_shares, total_amount,
                   amount_paid, payment_method, installment_plan, status,
                   created_at, updated_at
            FROM share_subscriptions
            WHERE subscription_id = $1
        """, subscription_id)
        
        if not subscription:
            raise HTTPException(status_code=404, detail="Subscription not found")

        owns_subscription = subscription['user_id'] == user.sub or (
            subscription['user_id'] is None and user.email and
            user.email.casefold() == subscription['email'].casefold()
        )
        if not owns_subscription:
            role = await conn.fetchrow("""
                SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id
                WHERE ur.user_id = $1 AND r.role_name IN ('admin', 'super_admin')
                LIMIT 1
            """, user.sub)
            if not role:
                raise HTTPException(status_code=403, detail="You do not have access to this subscription")
        
        total_amount = Decimal(str(subscription['total_amount']))
        amount_paid = Decimal(str(subscription['amount_paid']))
        
        return SubscriptionStatus(
            subscription_id=subscription['subscription_id'],
            full_name=subscription['full_name'],
            email=subscription['email'],
            num_shares=subscription['num_shares'],
            total_amount=total_amount,
            amount_paid=amount_paid,
            amount_remaining=total_amount - amount_paid,
            payment_method=subscription['payment_method'],
            installment_plan=subscription['installment_plan'],
            status=subscription['status'],
            created_at=subscription['created_at'],
            updated_at=subscription['updated_at']
        )


@router.get("/subscriptions")
async def core_list_all_subscriptions(user: AuthorizedUser) -> SubscriptionListResponse:
    """List all subscriptions with summary statistics. For admin/monitoring purposes."""
    async with db_connection() as conn:
        role = await conn.fetchrow("""
            SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id
            WHERE ur.user_id = $1 AND r.role_name IN ('admin', 'super_admin')
            LIMIT 1
        """, user.sub)
        if not role:
            raise HTTPException(status_code=403, detail="Administrator access is required")
        subscriptions = await conn.fetch("""
            SELECT subscription_id, full_name, email, num_shares, 
                   total_amount, amount_paid, payment_method, status, payment_status, created_at,
                   payment_proof_path, payment_proof_verified, 
                   payment_proof_verified_at, payment_proof_verified_by,
                   payment_proof_uploaded_at
            FROM share_subscriptions
            ORDER BY created_at DESC
        """)
        
        subscription_items = [
            SubscriptionListItem(
                subscription_id=s['subscription_id'],
                full_name=s['full_name'],
                email=s['email'],
                num_shares=s['num_shares'],
                total_amount=float(s['total_amount']),
                amount_paid=float(s['amount_paid']),
                payment_method=s['payment_method'] or 'not_recorded',
                status=s['status'],
                payment_status=s['payment_status'] or s['status'],
                created_at=s['created_at'].isoformat(),
                payment_proof_path=s['payment_proof_path'],
                payment_proof_verified=s['payment_proof_verified'],
                payment_proof_verified_at=s['payment_proof_verified_at'].isoformat() if s['payment_proof_verified_at'] else None,
                payment_proof_verified_by=s['payment_proof_verified_by'],
                payment_proof_uploaded_at=s['payment_proof_uploaded_at'].isoformat() if s['payment_proof_uploaded_at'] else None
            )
            for s in subscriptions
        ]
        
        return SubscriptionListResponse(
            total_subscriptions=len(subscriptions),
            subscriptions=subscription_items
        )


@router.get("/my-public-subscriptions")
async def core_get_my_public_subscriptions(user: AuthorizedUser):
    """
    Get all share subscriptions for the current authenticated user.
    Public endpoint - accessible by any logged-in user to view their own subscriptions.
    """
    async with db_connection() as conn:
        # An unclaimed administrator-created record may be found by the signed-in
        # identity-provider email. A record owned by another identity never may.
        user_email = user.email
        
        # Get user's subscriptions - match by user_id OR email
        if user_email:
            subscriptions = await conn.fetch("""
                SELECT id, subscription_id, user_id, full_name, email, phone, id_number,
                       num_shares, share_class, instrument_type, source_reference,
                       coalesce((SELECT r.reference FROM investor_subscription_references r WHERE r.subscription_id=share_subscriptions.subscription_id),certificate_number,source_reference) AS payment_reference,
                       purchase_currency,total_amount, amount_paid, payment_method, payment_status,
                       installment_plan, status, certificate_number, certificate_issued_date,
                       certificate_url, payment_deadline, created_at, updated_at,
                       created_by_admin, admin_user_id
                FROM share_subscriptions
                WHERE user_id = $1 OR (user_id IS NULL AND instrument_type='ordinary' AND lower(email) = lower($2))
                   OR investor_person_id IN (SELECT person_id FROM platform.identity_mapping WHERE provider='stack_auth' AND subject=$1 AND status='verified')
                ORDER BY created_at DESC
            """, user.sub, user_email)
        else:
            subscriptions = await conn.fetch("""
                SELECT id, subscription_id, user_id, full_name, email, phone, id_number,
                       num_shares, share_class, instrument_type, source_reference,
                       coalesce((SELECT r.reference FROM investor_subscription_references r WHERE r.subscription_id=share_subscriptions.subscription_id),certificate_number,source_reference) AS payment_reference,
                       purchase_currency,total_amount, amount_paid, payment_method, payment_status,
                       installment_plan, status, certificate_number, certificate_issued_date,
                       certificate_url, payment_deadline, created_at, updated_at,
                       created_by_admin, admin_user_id
                FROM share_subscriptions
                WHERE user_id = $1
                ORDER BY created_at DESC
            """, user.sub)
        
        # Calculate summary
        total_shares = sum((s['num_shares'] or 0) for s in subscriptions if s.get('instrument_type','ordinary')=='ordinary' and s['status'] in ['active', 'completed', 'partial', 'pending'])
        total_investment = sum(Decimal(str(s['total_amount'])) for s in subscriptions if s['status'] != 'cancelled')
        active_subs = sum(1 for s in subscriptions if s['status'] in ['active', 'pending', 'partial', 'completed'])
        pending_payments = sum(Decimal(str(s['total_amount'])) - Decimal(str(s['amount_paid'])) 
                             for s in subscriptions if s['status'] in ['active', 'pending', 'partial'])
        certificates_issued = sum(1 for s in subscriptions if s['certificate_number'])
        
        # Check if any admin-created subscriptions exist
        has_admin_created = any(s.get('created_by_admin', False) for s in subscriptions)
        
        summary = SubscriptionSummary(
            total_shares_owned=total_shares,
            total_investment_amount=total_investment,
            active_subscriptions=active_subs,
            pending_payments=pending_payments,
            certificates_issued=certificates_issued
        )
        
        # Format subscriptions
        formatted_subs = [
            {
                "id": s['id'],
                "subscription_id": s['subscription_id'],
                "user_id": s['user_id'],
                "full_name": s['full_name'],
                "email": s['email'],
                "num_shares": s['num_shares'],
                "instrument_type": s.get('instrument_type','ordinary'),
                "source_reference": s.get('source_reference'),
                "payment_reference": s.get('payment_reference') or s.get('certificate_number') or s['subscription_id'],
                "share_class": s['share_class'] or "Class B",
                "purchase_currency": s.get('purchase_currency') or ('ZAR' if (s['share_class'] or 'Class B')=='Class B' else 'LSL'),
                "total_amount": str(s['total_amount']),
                "amount_paid": str(s['amount_paid']),
                "payment_method": s['payment_method'],
                "payment_status": s['payment_status'] or s['status'],
                "status": s['status'],
                "certificate_number": s['certificate_number'],
                "certificate_url": s['certificate_url'],
                "payment_deadline": s['payment_deadline'].isoformat() if s['payment_deadline'] else None,
                "created_at": s['created_at'].isoformat() if s['created_at'] else None,
                "created_by_admin": s.get('created_by_admin', False),
                "admin_user_id": s.get('admin_user_id')
            }
            for s in subscriptions
        ]
        
        return {
            "summary": summary.model_dump(),
            "subscriptions": formatted_subs,
            "has_admin_created_subscriptions": has_admin_created
        }


@router.get("/my-subscriptions")
async def core_get_my_subscriptions(user: AuthorizedUser):
    """
    Get all share subscriptions for the current user.
    Accessible by board members, admin and back-office roles.
    Regular public investors access certificates via QR codes.
    """
    has_admin_access = await check_user_has_any_role(user.sub, ['super_admin', 'back_office'])
    
    # Check if user is a board member
    async with db_connection() as conn:
        board_member = await conn.fetchrow(
            "SELECT id FROM board_members WHERE user_id = $1 AND status = 'active'",
            user.sub
        )
        is_board_member = board_member is not None
    
    if not has_admin_access and not is_board_member:
        raise HTTPException(
            status_code=403, 
            detail="Regular investors access certificates via QR codes sent to their email. This endpoint is only for board members and administrators."
        )
    
    async with db_connection() as conn:
        user_email = user.email
        
        # Get user's subscriptions - match by user_id OR email
        if user_email:
            subscriptions = await conn.fetch("""
                SELECT id, subscription_id, user_id, full_name, email, phone, id_number,
                       num_shares, share_class, instrument_type, source_reference, total_amount, amount_paid, payment_method, payment_status,
                       installment_plan, status, certificate_number, certificate_issued_date,
                       certificate_url, created_at, updated_at
                FROM share_subscriptions
                WHERE user_id = $1 OR (user_id IS NULL AND instrument_type='ordinary' AND lower(email) = lower($2))
                   OR investor_person_id IN (SELECT person_id FROM platform.identity_mapping WHERE provider='stack_auth' AND subject=$1 AND status='verified')
                ORDER BY created_at DESC
            """, user.sub, user_email)
        else:
            subscriptions = await conn.fetch("""
                SELECT id, subscription_id, user_id, full_name, email, phone, id_number,
                       num_shares, share_class, instrument_type, source_reference, total_amount, amount_paid, payment_method, payment_status,
                       installment_plan, status, certificate_number, certificate_issued_date,
                       certificate_url, created_at, updated_at
                FROM share_subscriptions
                WHERE user_id = $1
                ORDER BY created_at DESC
            """, user.sub)
        
        # Calculate summary
        total_shares = sum((s['num_shares'] or 0) for s in subscriptions if s.get('instrument_type','ordinary')=='ordinary' and s['status'] in ['completed', 'partial', 'pending'])
        total_investment = sum(Decimal(str(s['total_amount'])) for s in subscriptions if s['status'] != 'cancelled')
        active_subs = sum(1 for s in subscriptions if s['status'] in ['pending', 'partial', 'completed'])
        pending_payments = sum(Decimal(str(s['total_amount'])) - Decimal(str(s['amount_paid'])) 
                             for s in subscriptions if s['status'] in ['pending', 'partial'])
        certificates_issued = sum(1 for s in subscriptions if s['certificate_number'])
        
        summary = SubscriptionSummary(
            total_shares_owned=total_shares,
            total_investment_amount=total_investment,
            active_subscriptions=active_subs,
            pending_payments=pending_payments,
            certificates_issued=certificates_issued
        )
        
        # Format subscriptions
        formatted_subs = []
        for s in subscriptions:
            formatted_subs.append({
                "id": s['id'],
                "subscription_id": s['subscription_id'],
                "share_class": s.get('share_class', 'N/A'),
                "num_shares": s['num_shares'],
                "instrument_type": s.get('instrument_type','ordinary'),
                "source_reference": s.get('source_reference'),
                "total_amount": float(s['total_amount']),
                "amount_paid": float(s['amount_paid']),
                "payment_status": s['payment_status'],
                "status": s['status'],
                "certificate_number": s['certificate_number'],
                "certificate_url": s['certificate_url'],
                "created_at": s['created_at'].isoformat(),
            })
        
        return {
            "summary": summary.model_dump(),
            "subscriptions": formatted_subs
        }


@router.get("/subscription/{subscription_id}/details")
async def core_get_subscription_details(subscription_id: str, user: AuthorizedUser) -> dict:
    """Get detailed subscription info with payment history and certificate"""
    async with db_connection() as conn:
        user_email = user.email
        
        # Get subscription
        sub = await conn.fetchrow("""
            SELECT id, subscription_id, user_id, full_name, email, phone, id_number,
                   num_shares, share_class, instrument_type, source_reference, total_amount, amount_paid, payment_method, payment_status,
                   installment_plan, status, certificate_number, certificate_issued_date,
                   certificate_url, created_at, updated_at
            FROM share_subscriptions
            WHERE subscription_id = $1 AND
                  (user_id = $2 OR (user_id IS NULL AND instrument_type='ordinary' AND lower(email) = lower($3))
                   OR investor_person_id IN (SELECT person_id FROM platform.identity_mapping WHERE provider='stack_auth' AND subject=$2 AND status='verified'))
        """, subscription_id, user.sub, user_email)
        
        if not sub:
            raise HTTPException(status_code=404, detail="Subscription not found")
        
        # Get payment history
        payments = await conn.fetch("""
            SELECT id, subscription_id, payment_reference, amount, payment_method,
                   payment_date, payment_proof_url, status, verified_by, verified_at,
                   notes, created_at
            FROM subscription_payments
            WHERE subscription_id = $1
            ORDER BY payment_date DESC
        """, sub['id'])
        
        # Get certificate info if exists
        certificate = None
        if sub['certificate_number']:
            cert_row = await conn.fetchrow("""
                SELECT certificate_number, shares_count, issue_date, certificate_url,
                       status, signed_at, signed_by
                FROM share_certificates
                WHERE certificate_number = $1
            """, sub['certificate_number'])
            
            if cert_row:
                certificate = {
                    "certificate_number": cert_row['certificate_number'],
                    "shares_count": cert_row['shares_count'],
                    "issue_date": cert_row['issue_date'].isoformat() if cert_row['issue_date'] else None,
                    "certificate_url": cert_row['certificate_url'],
                    "status": cert_row['status'],
                    "signed_at": cert_row['signed_at'].isoformat() if cert_row['signed_at'] else None,
                    "signed_by": cert_row['signed_by']
                }
        
        return {
            "subscription": {
                "subscription_id": sub['subscription_id'],
                "full_name": sub['full_name'],
                "email": sub['email'],
                "phone": sub['phone'],
                "id_number": sub['id_number'],
                "num_shares": sub['num_shares'],
                "share_class": sub['share_class'] or "Class B",
                "total_amount": float(sub['total_amount']),
                "amount_paid": float(sub['amount_paid']),
                "payment_method": sub['payment_method'],
                "payment_status": sub['payment_status'],
                "status": sub['status'],
                "created_at": sub['created_at'].isoformat() if sub['created_at'] else None
            },
            "payments": [
                {
                    "id": p['id'],
                    "payment_reference": p['payment_reference'],
                    "amount": float(p['amount']),
                    "payment_method": p['payment_method'],
                    "payment_date": p['payment_date'].isoformat() if p['payment_date'] else None,
                    "status": p['status'],
                    "verified_by": p['verified_by'],
                    "verified_at": p['verified_at'].isoformat() if p['verified_at'] else None,
                    "notes": p['notes']
                }
                for p in payments
            ],
            "certificate": certificate
        }


@router.get("/config")
async def core_get_subscription_config() -> SubscriptionConfig:
    """Get subscription system configuration"""
    async with db_connection() as conn:
        config = await conn.fetchrow("""
            SELECT price_per_share, min_subscription, max_subscription,
                   available_shares, total_issued, is_active
            FROM share_config
            WHERE is_active = TRUE
            ORDER BY updated_at DESC, id DESC LIMIT 1
        """)
        
        if not config:
            raise HTTPException(status_code=404, detail="Configuration not found")
        
        return SubscriptionConfig(
            price_per_share=config['price_per_share'],
            min_shares=config['min_subscription'],
            max_shares=config['max_subscription'],
            total_shares_available=config['available_shares'],
            total_shares_issued=config['total_issued'],
            offering_status='open' if config['is_active'] else 'closed',
            offering_start_date=None,
            offering_end_date=None,
            auto_issue_certificate=False,
            payment_methods=['Bank Transfer'],
            bank_account_details=None,
        )
