"""
User Management API - Registration and Profile Management
"""
from fastapi import APIRouter, HTTPException, Header, Query, Request, UploadFile, File
from app import runtime
import asyncpg
import re
from app.env import Mode, mode
from app.auth import AuthorizedUser
from app.libs.user_models import (
    UserRegistrationRequest, UserProfileResponse, UserProfileUpdate,
    UserDetailsResponse, SecurityInfo, ActivitySummary, RoleMetadata,
    BoardMemberData, InvestorData, CustomerData
)
from app.libs.rbac import assign_role_to_user, check_user_has_role, check_user_has_any_role
from app.libs.occ import update_with_version_check, ConcurrencyError
from app.libs.outbox import write_to_outbox, AggregateType, EventType
from app.libs.identity_service import IdentityService, IdentityValidationResult, ProfileCompletenessResult
from pydantic import BaseModel, Field
from typing import Optional, List
from datetime import datetime, timezone
from app.apis.board_mapping import auto_sync_single_user
import httpx
import os

router = APIRouter(prefix="/users")


def map_db_to_response(db_row: dict) -> dict:
    """Map database field names to API response field names"""
    mapped = dict(db_row)
    
    # Map picture URLs
    if 'selfie_picture_url' in mapped:
        mapped['profile_picture_selfie_url'] = mapped.pop('selfie_picture_url')
    if 'half_body_picture_url' in mapped:
        mapped['profile_picture_half_body_url'] = mapped.pop('half_body_picture_url')
    
    if mapped.get('cv_document_url'):
        mapped['cv_filename'] = mapped['cv_document_url'].removeprefix('cv_uploads_'+str(mapped.get('user_id',''))+'_').split('/')[-1]
    return mapped


# ========== Database Connection ==========

async def get_db_connection():
    """Get database connection"""
    db_url = os.environ.get("DATABASE_URL_DEV" if mode == Mode.DEV else "DATABASE_URL_PROD")
    return await asyncpg.connect(db_url)


# ========== Helper Functions ==========

async def calculate_profile_completion(user_id: str, conn) -> int:
    """Persist completion of requirements applicable to the person's services."""
    from app.libs.profile_progress import profile_progress
    profile = await conn.fetchrow('SELECT * FROM user_profiles WHERE user_id=$1', user_id)
    if not profile:
        return 0
    stages, subscribed = await get_profile_stages(conn, user_id)
    roles = await conn.fetch('SELECT r.role_name FROM user_roles ur JOIN roles r ON r.id=ur.role_id WHERE ur.user_id=$1', user_id)
    progress = profile_progress(dict(profile), stages, [row['role_name'] for row in roles], subscribed)
    values = progress['profile_completion_by_stage'].values()
    return round(sum(values) / len(progress['profile_completion_by_stage']))


async def update_profile_completion(user_id: str) -> None:
    """Update profile completion percentage for a user"""
    conn = await get_db_connection()
    try:
        percentage = await calculate_profile_completion(user_id, conn)
        profile_completed = percentage == 100
        
        await conn.execute("""
            UPDATE user_profiles
            SET profile_completion_percentage = $1,
                profile_completed = $2,
                updated_at = NOW()
            WHERE user_id = $3
        """, percentage, profile_completed, user_id)
    finally:
        await conn.close()


async def get_missing_profile_fields(user_id: str, conn) -> List[str]:
    """Get list of missing required profile fields"""
    profile = await conn.fetchrow("""
        SELECT 
            full_name, phone, id_number, email,
            street_address, city, state_province, postal_code, country,
            date_of_birth, nationality, occupation
        FROM user_profiles
        WHERE user_id = $1
    """, user_id)
    
    if not profile:
        return []
    
    field_labels = {
        'full_name': 'Full Name',
        'phone': 'Phone Number',
        'id_number': 'ID Number',
        'street_address': 'Street Address',
        'city': 'City',
        'postal_code': 'Postal Code',
        'country': 'Country',
        'date_of_birth': 'Date of Birth',
        'nationality': 'Nationality'
    }
    
    missing = []
    for field, label in field_labels.items():
        if not profile.get(field):
            missing.append(label)
    
    return missing


# ========== Registration Endpoint ==========

@router.post("/register")
async def register_user(request: UserRegistrationRequest, user: AuthorizedUser) -> UserProfileResponse:
    """
    Complete user registration after Stack Auth signup.
    Stores extended profile data in our database.
    Note: User must be authenticated via Stack Auth first.
    """
    print(f"🔥 Registration request received for user {user.sub}")
    print(f"📋 Request data: {request.model_dump()}")
    
    conn = await get_db_connection()
    
    try:
        # Check if user already has a profile
        existing = await conn.fetchrow(
            "SELECT id FROM user_profiles WHERE user_id = $1",
            user.sub
        )
        
        if existing:
            raise HTTPException(status_code=400, detail="User profile already exists")
        
        # Check if email is already registered
        email_exists = await conn.fetchrow(
            "SELECT id FROM user_profiles WHERE email = $1",
            request.email
        )
        
        if email_exists:
            raise HTTPException(status_code=400, detail="Email address already registered")
        
        # Create user profile with all fields
        async with conn.transaction():
            await conn.execute("""
                INSERT INTO user_profiles (
                    user_id, email, full_name, phone, id_number, account_type, status,
                    street_address, city, state_province, postal_code, country,
                    date_of_birth, nationality, occupation, employer, linkedin_profile,
                    business_name, company_registration_number, tax_id
                )
                VALUES ($1, $2, $3, $4, $5, $6, 'active', $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19)
            """, user.sub, request.email, request.full_name, request.phone,
                request.id_number, request.account_type,
                request.street_address, request.city, request.state_province, request.postal_code, request.country,
                request.date_of_birth, request.nationality, request.occupation, request.employer, 
                request.linkedin_profile, request.business_name, request.company_registration_number, request.tax_id)
        
        # Fetch the created profile
        profile = await conn.fetchrow("""
            SELECT user_id, email, full_name, phone, id_number, account_type, status, created_at,
                   street_address, city, state_province, postal_code, country,
                   date_of_birth, nationality, gender, occupation, employer, linkedin_profile,
                   selfie_picture_url, half_body_picture_url, cv_document_url, cv_uploaded_at,
                   business_name, company_registration_number, tax_id,
                   email_verified, mobile_verified, citizenship_status, profile_completion_percentage,
                   profile_completed, profile_completion_dismissed_at, profile_steps_completed, id_type, version, bio
            FROM user_profiles
            WHERE user_id = $1
        """, user.sub)
        
        print(f"✅ New user registered: {request.full_name} ({request.email}) - {request.account_type} banking")
        
        return UserProfileResponse(**{k: v for k, v in map_db_to_response(dict(profile)).items() if k in UserProfileResponse.__fields__})
        
    finally:
        await conn.close()
    
# ========== Profile Retrieval Endpoints ==========

async def get_profile_stages(conn: asyncpg.Connection, user_id: str) -> tuple[List[str], bool]:
    """Grant views from actual services and roles, not the registration account type."""
    stages = ["basic"]
    accounts_table = await conn.fetchval("SELECT to_regclass('public.accounts')")
    if accounts_table and await conn.fetchval(
        "SELECT EXISTS(SELECT 1 FROM accounts WHERE user_id = $1)", user_id
    ):
        stages.append("standard")

    advanced_role = await conn.fetchval("""
        SELECT EXISTS(
            SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id
            WHERE ur.user_id = $1 AND r.role_name = ANY($2::text[])
        )
    """, user_id, ["investor", "shareholder", "employee", "board_member", "staff", "back_office", "admin", "super_admin"])
    has_subscription = await conn.fetchval("""
        SELECT EXISTS(
            SELECT 1 FROM share_subscriptions
            WHERE user_id = $1 AND status != 'cancelled'
        )
    """, user_id)
    if advanced_role or has_subscription:
        stages.append("advanced")
    return stages, bool(has_subscription)


PROFILE_CHAT_QUESTIONS = {
    'phone': ('What mobile number should we use to reach you?', 'For example, +266 5000 0000'),
    'occupation': ('What work do you currently do?', 'For example, teacher or self-employed'),
    'source_of_funds': ('Where will your investment funds come from?', 'For example, salary or business income'),
    'investor_type': ('Are you investing as an individual or an organisation?', 'For example, individual'),
    'investment_purpose': ('What is the main reason for your investment?', 'For example, long-term growth'),
}


async def _next_profile_chat_question(conn, user_id):
    from app.libs.profile_progress import profile_progress
    profile = await conn.fetchrow('SELECT * FROM user_profiles WHERE user_id=$1', user_id)
    if not profile:
        return None
    stages, subscribed = await get_profile_stages(conn, user_id)
    roles = [row['role_name'] for row in await conn.fetch('''SELECT r.role_name FROM user_roles ur
        JOIN roles r ON r.id=ur.role_id WHERE ur.user_id=$1''', user_id)]
    missing = profile_progress(dict(profile), stages, roles, subscribed)['profile_missing_by_stage']
    state = await conn.fetchrow('SELECT * FROM investor_profile_questions WHERE user_id=$1', user_id)
    if state and state['snoozed_until'] and state['snoozed_until'] > datetime.now(timezone.utc):
        return None
    suppressed = set(state['suppressed_fields'] or []) if state else set()
    for fields in missing.values():
        for field in fields:
            if field in PROFILE_CHAT_QUESTIONS and field not in suppressed:
                prompt, hint = PROFILE_CHAT_QUESTIONS[field]
                return {'field': field, 'prompt': prompt, 'hint': hint}
    return None


class ProfileChatResponse(BaseModel):
    field: str
    action: str
    answer: Optional[str] = None


@router.get('/profile-question')
async def get_profile_question(user: AuthorizedUser):
    conn = await get_db_connection()
    try:
        from app.libs.basic_profile import ensure_basic_profile
        await ensure_basic_profile(conn, user.sub, user.email, user.name)
        state = await conn.fetchrow('SELECT shown_date,shown_count FROM investor_profile_questions WHERE user_id=$1', user.sub)
        today = await conn.fetchval("SELECT (now() AT TIME ZONE 'Africa/Johannesburg')::date")
        if state and state['shown_date'] == today and state['shown_count'] >= 1:
            return {'question': None}
        return {'question': await _next_profile_chat_question(conn, user.sub)}
    finally:
        await conn.close()


@router.post('/profile-question')
async def answer_profile_question(request: ProfileChatResponse, user: AuthorizedUser):
    if request.action not in ('answer', 'later', 'never') or request.field not in PROFILE_CHAT_QUESTIONS:
        raise HTTPException(400, 'Choose answer, later or never for the displayed question.')
    conn = await get_db_connection()
    try:
        async with conn.transaction():
            await conn.execute('''INSERT INTO investor_profile_questions(user_id) VALUES($1)
                ON CONFLICT(user_id) DO NOTHING''', user.sub)
            state = await conn.fetchrow('SELECT * FROM investor_profile_questions WHERE user_id=$1 FOR UPDATE', user.sub)
            question = await _next_profile_chat_question(conn, user.sub)
            if not question or question['field'] != request.field:
                raise HTTPException(409, 'This question has changed. Refresh your profile and try again.')
            if request.action == 'answer':
                value = (request.answer or '').strip()
                if len(value) < 2 or len(value) > 240:
                    raise HTTPException(400, 'Enter an answer between 2 and 240 characters.')
                if request.field == 'phone' and not re.fullmatch(r'[+0-9 ()-]{7,25}', value):
                    raise HTTPException(400, 'Enter a valid mobile number, including the country code.')
                await conn.execute(f'''UPDATE user_profiles SET {request.field}=$2, version=version+1,
                    updated_at=now() WHERE user_id=$1 AND ({request.field} IS NULL OR trim({request.field})='')''', user.sub, value)
                completion = await calculate_profile_completion(user.sub, conn)
                await conn.execute('''UPDATE user_profiles SET profile_completion_percentage=$2,
                    profile_completed=($2=100) WHERE user_id=$1''', user.sub, completion)
                await write_to_outbox(conn=conn,aggregate_type=AggregateType.USER_PROFILE,
                    aggregate_id=user.sub,event_type=EventType.PROFILE_UPDATED,
                    payload={'user_id':user.sub,'updated_fields':[request.field],'source':'profile_chat'})
            elif request.action == 'later':
                await conn.execute('''UPDATE investor_profile_questions SET snoozed_until=now()+interval '7 days'
                    WHERE user_id=$1''',user.sub)
            else:
                await conn.execute('''UPDATE investor_profile_questions SET suppressed_fields=
                    array_append(suppressed_fields,$2) WHERE user_id=$1''',user.sub,request.field)
            await conn.execute('''UPDATE investor_profile_questions SET shown_date=(now() AT TIME ZONE 'Africa/Johannesburg')::date,
                shown_count=CASE WHEN shown_date=(now() AT TIME ZONE 'Africa/Johannesburg')::date
                    THEN shown_count+1 ELSE 1 END,updated_at=now() WHERE user_id=$1''',user.sub)
        return {'ok': True, 'saved': request.action == 'answer'}
    finally:
        await conn.close()


class InvestorReminderPreference(BaseModel):
    days: int


@router.post('/investor-reminders/pause')
async def pause_investor_reminders(request: InvestorReminderPreference, user: AuthorizedUser):
    from app.libs.investor_engagement import pause_emails
    try:
        return await pause_emails(user.sub, request.days)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error

@router.get("/profile")
async def get_user_profile(user: AuthorizedUser) -> UserProfileResponse:
    """Get the current user's profile"""
    conn = await get_db_connection()
    
    try:
        from app.libs.basic_profile import ensure_basic_profile
        await ensure_basic_profile(conn, user.sub, user.email, user.name)
        profile = await conn.fetchrow("""
            SELECT user_id, email, full_name, phone, id_number, account_type, status, created_at,
                   street_address, city, state_province, postal_code, country,
                   date_of_birth, nationality, gender, occupation, employer, linkedin_profile,
                   source_of_funds, investor_type, investment_purpose,
                   selfie_picture_url, half_body_picture_url, cv_document_url, cv_uploaded_at,
                   business_name, company_registration_number, tax_id,
                   email_verified, mobile_verified, citizenship_status, profile_completion_percentage,
                   profile_completed, profile_completion_dismissed_at, profile_steps_completed, id_type, version, bio
            FROM user_profiles
            WHERE user_id = $1
        """, user.sub)
        
        if not profile:
            raise HTTPException(status_code=404, detail="User profile not found. Please complete registration.")
        
        response_data = map_db_to_response(dict(profile))
        stages, has_subscription = await get_profile_stages(conn, user.sub)
        response_data["profile_stages"] = stages
        response_data["has_investment_subscription"] = has_subscription
        from app.libs.profile_progress import profile_progress
        role_rows = await conn.fetch('SELECT r.role_name FROM user_roles ur JOIN roles r ON r.id=ur.role_id WHERE ur.user_id=$1', user.sub)
        response_data.update(profile_progress(dict(profile), stages, [row['role_name'] for row in role_rows], has_subscription))
        return UserProfileResponse(**{k: v for k, v in response_data.items() if k in UserProfileResponse.__fields__})
        
    finally:
        await conn.close()


@router.get("/profile/{user_id}")
async def get_user_profile_by_id(user_id: str, user: AuthorizedUser) -> UserDetailsResponse:
    """Get comprehensive user details by user ID (admin use)"""
    conn = await get_db_connection()
    
    try:
        allowed = await conn.fetchval(
            """SELECT EXISTS (SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id
               WHERE ur.user_id=$1 AND r.role_name IN ('admin','super_admin','back_office'))""",
            user.sub,
        )
        if not allowed:
            raise HTTPException(status_code=403, detail="Administrator access is required to view another user's profile.")
        # Get basic profile
        profile = await conn.fetchrow("""
            SELECT user_id, email, full_name, phone, id_number, account_type, status, created_at,
                   email_verified, mobile_verified, profile_completion_percentage
            FROM user_profiles
            WHERE user_id = $1
        """, user_id)
        
        if not profile:
            raise HTTPException(status_code=404, detail="User profile not found")
        
        # Get security info
        security_data = await conn.fetchrow("""
            SELECT 
                COALESCE(email_verified, false) as email_verified,
                COALESCE(mobile_verified, false) as phone_verified,
                (status = 'suspended') as is_suspended,
                CAST(NULL AS TEXT) as suspension_reason,
                CAST(NULL AS TIMESTAMP) as suspended_at,
                CAST(NULL AS TEXT) as suspended_by,
                0 as suspension_count
            FROM user_profiles
            WHERE user_id = $1
        """, user_id)
        
        # Get activity summary
        activity_data = await conn.fetchrow("""
            SELECT 
                0 as login_count,
                CAST(NULL AS TIMESTAMP) as last_login_at,
                CAST(NULL AS TEXT) as last_login_ip,
                created_at as registration_date,
                EXTRACT(DAY FROM NOW() - created_at)::int as days_since_registration
            FROM user_profiles
            WHERE user_id = $1
        """, user_id)
        
        # Get roles
        role_rows = await conn.fetch("""
            SELECT r.role_name, ur.assigned_at, ur.assigned_by,
                   (SELECT full_name FROM user_profiles WHERE user_id = ur.assigned_by) as assigned_by_name
            FROM user_roles ur
            INNER JOIN roles r ON ur.role_id = r.id
            WHERE ur.user_id = $1
        """, user_id)
        
        roles = [
            RoleMetadata(
                role_name=row['role_name'],
                assigned_at=row['assigned_at'],
                assigned_by=row['assigned_by'],
                assigned_by_name=row['assigned_by_name']
            )
            for row in role_rows
        ]
        
        # Get board member data if applicable
        board_member_data = None
        board_row = await conn.fetchrow("""
            SELECT position, status, appointed_date, term_end_date, term_years,
                   COALESCE(total_shares, 0)::int as total_shares,
                   0 as documents_count,
                   'compliant' as compliance_status
            FROM board_members
            WHERE user_id = $1
        """, user_id)
        
        if board_row:
            board_member_data = BoardMemberData(**dict(board_row))
        
        # Get investor data if applicable
        investor_data = None
        investor_row = await conn.fetchrow("""
            SELECT 
                COALESCE(SUM(s.total_amount), 0)::float as total_invested_lsl,
                0::float as total_invested_zar,
                COALESCE(COUNT(*) FILTER (WHERE s.status = 'active'), 0)::int as active_subscriptions_count,
                COALESCE(COUNT(*), 0)::int as total_subscriptions_count,
                COALESCE(COUNT(*) FILTER (WHERE s.payment_status = 'paid'), 0)::int as subscriptions_paid,
                COALESCE(COUNT(*) FILTER (WHERE s.payment_status = 'pending'), 0)::int as subscriptions_pending,
                COALESCE(SUM(s.num_shares), 0)::int as total_shares,
                COALESCE(SUM(s.total_amount), 0)::float as portfolio_value_lsl,
                0::float as portfolio_value_zar
            FROM share_subscriptions s
            WHERE s.user_id = $1
        """, user_id)
        
        if investor_row and investor_row['total_subscriptions_count'] > 0:
            investor_data = InvestorData(**dict(investor_row))
        
        # Customer data (banking) - stub for now
        customer_data = None
        
        # Build response
        return UserDetailsResponse(
            user_id=profile['user_id'],
            email=profile['email'],
            full_name=profile['full_name'],
            phone=profile['phone'],
            id_number=profile['id_number'],
            status=profile['status'],
            profile_completion_percentage=profile['profile_completion_percentage'] or 0,
            roles=roles,
            board_member_data=board_member_data,
            investor_data=investor_data,
            customer_data=customer_data,
            activity=ActivitySummary(**dict(activity_data)),
            security=SecurityInfo(**dict(security_data))
        )
        
    finally:
        await conn.close()


# ========== Profile Update Endpoint ==========

@router.put("/profile")
async def update_user_profile(request: UserProfileUpdate, user: AuthorizedUser) -> UserProfileResponse:
    """Update the current user's profile with optimistic concurrency control"""
    conn = await get_db_connection()
    
    try:
        from app.libs.basic_profile import ensure_basic_profile
        await ensure_basic_profile(conn, user.sub, user.email, user.name)
        # Get current version if not provided
        if request.version is None:
            current_version = await conn.fetchval(
                "SELECT version FROM user_profiles WHERE user_id = $1",
                user.sub
            )
            if current_version is None:
                raise HTTPException(status_code=404, detail="User profile not found")
            expected_version = current_version
        else:
            expected_version = request.version
        
        # Build update dictionary (exclude version field)
        update_data = {}
        
        for field in ['full_name', 'phone', 'account_type', 'identity_type', 'id_country_of_issue', 'id_number', 'street_address', 'city',
                      'state_province', 'postal_code', 'country', 'date_of_birth', 'nationality',
                      'gender', 'occupation', 'employer', 'linkedin_profile', 
                      'profile_picture_selfie_url', 'profile_picture_half_body_url', 'cv_document_url',
                      'business_name', 'company_registration_number', 'tax_id', 'citizenship_status', 'bio',
                      'source_of_funds', 'investor_type', 'investment_purpose']:
            value = getattr(request, field, None)
            if value is not None:
                db_field = 'selfie_picture_url' if field == 'profile_picture_selfie_url' else \
                           'half_body_picture_url' if field == 'profile_picture_half_body_url' else field
                update_data[db_field] = value
        
        if not update_data:
            raise HTTPException(status_code=400, detail="No fields to update")
        
        # Start transaction
        async with conn.transaction():
            set_parts = []
            values = []
            param_count = 1
            
            for column, value in update_data.items():
                set_parts.append(f"{column} = ${param_count}")
                values.append(value)
                param_count += 1
            
            # If CV was updated, set cv_uploaded_at to NOW()
            if 'cv_document_url' in update_data:
                set_parts.append("cv_uploaded_at = NOW()")
            
            set_parts.append("version = version + 1")
            set_parts.append("updated_at = NOW()")
            
            values.extend([user.sub, expected_version])
            
            query = f"""
                UPDATE user_profiles
                SET {', '.join(set_parts)}
                WHERE user_id = ${param_count} AND version = ${param_count + 1}
                RETURNING *
            """
            
            profile = await conn.fetchrow(query, *values)
            
            if profile is None:
                exists = await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM user_profiles WHERE user_id = $1)",
                    user.sub
                )
                
                if not exists:
                    raise HTTPException(status_code=404, detail="User profile not found")
                
                raise ConcurrencyError(
                    "Concurrent modification detected. The record was updated by another process. "
                    "Please refresh and try again."
                )
            
            # Calculate profile completion using the comprehensive function
            completion_percentage = await calculate_profile_completion(user.sub, conn)
            profile_completed = completion_percentage == 100
            
            # Update completion fields
            await conn.execute("""
                UPDATE user_profiles
                SET profile_completion_percentage = $1,
                    profile_completed = $2
                WHERE user_id = $3
            """, completion_percentage, profile_completed, user.sub)
            
            # Fetch updated profile with new completion percentage
            profile = await conn.fetchrow("""
                SELECT * FROM user_profiles WHERE user_id = $1
            """, user.sub)
            
            # Write event to outbox
            await write_to_outbox(
                conn=conn,
                aggregate_type=AggregateType.USER_PROFILE,
                aggregate_id=user.sub,
                event_type=EventType.PROFILE_UPDATED,
                payload={
                    "user_id": user.sub,
                    "updated_fields": list(update_data.keys()),
                    "profile_completion": profile["profile_completion_percentage"],
                    "profile_completed": profile["profile_completed"],
                    "version": profile["version"]
                }
            )
        
        print(f"📝 Profile updated: {profile['email']} ({profile['profile_completion_percentage']}% complete, v{profile['version']})")
        # AUTO-BIO: Generate bio automatically if profile is 80%+ complete and no bio exists
        if completion_percentage >= 80 and not profile.get('bio'):
            try:
                from app.apis.bio_generation import generate_bio_from_profile_data
                # Generate bio using the helper function
                generated_bio = await generate_bio_from_profile_data(user.sub, conn)
                # Save the bio to the profile
                await conn.execute("""
                    UPDATE user_profiles
                    SET bio = $1, updated_at = NOW()
                    WHERE user_id = $2
                """, generated_bio, user.sub)
                print(f"🤖 Auto-generated bio for {profile['email']} at {completion_percentage}% profile completion")
            except Exception as bio_error:
                # Non-critical - don't fail the profile update if bio generation fails
                print(f"⚠️  Auto-bio generation failed (non-critical): {str(bio_error)}")
        
        # AUTO-SYNC: Check if this user should be linked to a board member record
        try:
            sync_result = await auto_sync_single_user(conn, user.sub, profile['email'])
            if sync_result.success:
                print(f"✅ Auto-synced to board member record: {sync_result.board_member_id}")
            else:
                print(f"ℹ️  No board member sync needed for {profile['email']}")
        except Exception as sync_error:
            print(f"⚠️  Board member auto-sync failed (non-critical): {str(sync_error)}")
        
        return UserProfileResponse(**{k: v for k, v in map_db_to_response(dict(profile)).items() if k in UserProfileResponse.__fields__})
    except ConcurrencyError:
        raise
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ Error updating profile: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Failed to update profile: {str(e)}")
    finally:
        await conn.close()


# ========== Profile Completion Endpoints ==========

@router.post("/dismiss-profile-completion")
async def dismiss_profile_completion(user: AuthorizedUser):
    """Record that the user dismissed the profile completion modal"""
    conn = await get_db_connection()
    
    try:
        await conn.execute("""
            UPDATE user_profiles
            SET profile_completion_dismissed_at = NOW(),
                updated_at = NOW()
            WHERE user_id = $1
        """, user.sub)
        
        return {
            "success": True,
            "message": "Profile completion dismissed",
            "dismissed_at": datetime.now()
        }
        
    finally:
        await conn.close()


@router.post("/profile/completeness")
async def check_profile_completeness(
    body: dict,
    user: AuthorizedUser
):
    """Check if user's profile meets completeness requirements"""
    conn = await get_db_connection()
    
    try:
        profile = await conn.fetchrow("""
            SELECT 
                full_name, email, phone, id_number,
                street_address, city, state_province, postal_code, country,
                date_of_birth, nationality,
                source_of_funds, investor_type,
                occupation, employer_name
            FROM user_profiles
            WHERE user_id = $1
        """, user.sub)
        
        if not profile:
            raise HTTPException(status_code=404, detail="User profile not found")
        
        profile_dict = dict(profile)
        result = IdentityService.check_profile_completeness(
            profile=profile_dict,
            required_level=body.get('required_level', 'basic')
        )
        
        return result
        
    finally:
        await conn.close()


# ========== CV Upload Endpoint ==========

@router.post("/profile/upload-cv")
async def upload_cv(file: UploadFile, user: AuthorizedUser):
    """Store an immutable private CV file, then update only the profile reference."""
    from app.libs.profile_cv import save_cv
    return await save_cv(file,user)


@router.get('/profile/documents/cv')
async def download_cv(user: AuthorizedUser, download: bool = False):
    from app.libs.profile_cv import read_cv
    return await read_cv(user.sub,download)


@router.get('/admin/{user_id}/cv')
async def admin_download_cv(user_id: str,user: AuthorizedUser,download: bool=False):
    if not await check_user_has_any_role(user.sub,['admin','super_admin']):
        raise HTTPException(403,'Administrator access is required.')
    from app.libs.profile_cv import read_cv
    return await read_cv(user_id,download)


# ========== Profile Picture Upload Endpoint ==========

@router.post("/profile/upload-profile-picture")
async def upload_profile_picture(file: UploadFile, user: AuthorizedUser):
    """Upload profile picture for the user"""
    # Validate file type
    allowed_types = ["image/jpeg", "image/jpg", "image/png"]
    allowed_extensions = [".jpg", ".jpeg", ".png"]
    
    if file.content_type not in allowed_types:
        raise HTTPException(status_code=400, detail="Invalid file type. Only JPG and PNG images are allowed.")
    
    file_ext = file.filename.split(".")[-1].lower() if "." in file.filename else ""
    if f".{file_ext}" not in allowed_extensions:
        raise HTTPException(status_code=400, detail="Invalid file extension. Only .jpg, .jpeg, and .png files are allowed.")
    
    # Validate file size (5MB max)
    content = await file.read()
    max_size = 5 * 1024 * 1024  # 5MB
    if len(content) > max_size:
        raise HTTPException(status_code=400, detail="File too large. Maximum size is 5MB.")
    
    conn = await get_db_connection()
    
    try:
        # Get user profile with date of birth
        profile = await conn.fetchrow(
            "SELECT full_name, date_of_birth FROM user_profiles WHERE user_id = $1", 
            user.sub
        )
        
        if not profile or not profile['full_name']:
            raise HTTPException(status_code=400, detail="User profile not found or name is missing")
        
        if not profile['date_of_birth']:
            raise HTTPException(status_code=400, detail="Date of birth is required. Please complete your profile first.")
        
        # Generate filename: FirstName_ddMMyyyy.png
        name_parts = profile['full_name'].strip().split()
        first_name = name_parts[0] if name_parts else "User"
        
        # Format date of birth as ddMMyyyy
        from datetime import datetime as dt
        if isinstance(profile['date_of_birth'], str):
            dob = dt.fromisoformat(profile['date_of_birth'].replace('Z', '+00:00'))
        else:
            dob = profile['date_of_birth']
        
        dob_formatted = dob.strftime("%d%m%Y")
        new_filename = f"{first_name}_{dob_formatted}.{file_ext}"
        
        # Sanitize storage key
        def sanitize_storage_key(key: str) -> str:
            return re.sub(r'[^a-zA-Z0-9._-]', '', key)
        
        safe_filename = sanitize_storage_key(new_filename.replace(" ", "_"))
        storage_key = f"profile_pictures_{user.sub}_{safe_filename}"
        
        # Store in binary storage
        try:
            runtime.storage.binary.put(storage_key, content)
            print(f"✅ Profile picture uploaded to storage: {storage_key} ({len(content)} bytes)")
        except Exception as e:
            print(f"❌ Failed to store profile picture: {str(e)}")
            raise HTTPException(status_code=500, detail="Failed to store profile picture")
        
        # Generate picture URL (using image_management public endpoint)
        # Use full API path so frontend can access it
        picture_url = f"/routes/image-management/profile-picture/{storage_key}"
        
        # Update user profile with new picture URL
        await conn.execute("""
            UPDATE user_profiles
            SET selfie_picture_url = $1,
                updated_at = NOW()
            WHERE user_id = $2
        """, picture_url, user.sub)
        
        # Trigger profile completion recalculation
        await update_profile_completion(user.sub)
        
        print(f"📸 Profile picture uploaded for user {user.sub}: {new_filename}")
        
        return {
            "success": True,
            "message": "Profile picture uploaded successfully",
            "picture_url": picture_url,
            "filename": new_filename
        }
        
    except HTTPException:
        raise
    except Exception as e:
        print(f"❌ Failed to upload profile picture: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to upload profile picture")
    finally:
        await conn.close()


# ========== Identity Validation Endpoints ==========

@router.post("/validate-identity")
async def validate_identity(body: dict):
    """Validate identity document and extract data (for SA IDs)"""
    result = IdentityService.validate_and_extract(
        id_number=body.get('id_number'),
        country=body.get('country'),
        identity_type=body.get('identity_type')
    )
    return result


# ========== Admin User Management ==========

class UserListItem(BaseModel):
    """User item for list view"""
    user_id: str
    email: str
    full_name: Optional[str]
    phone: Optional[str]
    status: str
    account_type: str
    created_at: str
    profile_completion_percentage: int
    last_login: Optional[str] = None
    roles: List[str] = []
    subscription_count: int = 0
    board_count: int = 0
    has_investor_profile: bool = False


class UserListResponse(BaseModel):
    """Paginated user list response"""
    users: List[UserListItem]
    total: int
    page: int
    page_size: int
    total_pages: int


class UserSearchResponse(BaseModel):
    """User search response"""
    users: List[UserListItem]
    total: int


class SuspendUserRequest(BaseModel):
    """Request to suspend a user"""
    reason: str


class UserActionResponse(BaseModel):
    """Response for user action"""
    success: bool
    message: str


@router.get("/admin/list")
async def list_all_users(
    user: AuthorizedUser,
    page: int = Query(1, ge=1, description="Page number (1-indexed)"),
    page_size: int = Query(50, ge=1, le=100, description="Items per page"),
    status: str | None = Query(None, description="Filter by status (active, suspended, etc.)"),
    role: str | None = Query(None, max_length=40)
) -> UserListResponse:
    """
    List all users with pagination and optional filtering.
    Super admin only. Includes role information for each user.
    """
    # Check if user is super_admin
    is_admin = await check_user_has_any_role(user.sub, ["admin", "super_admin"])
    if not is_admin:
        raise HTTPException(status_code=403, detail="Only administrators can list users")
    
    conn = await get_db_connection()
    try:
        # Build query with optional status filter
        where_clause = ""
        params = []
        
        if status:
            where_clause = "WHERE status = $1"
            params = [status]
        
        if isinstance(role, str) and role:
            params.append(role)
            where_clause += (' AND ' if where_clause else 'WHERE ') + f"EXISTS (SELECT 1 FROM user_roles ur JOIN roles r ON r.id=ur.role_id WHERE ur.user_id=user_profiles.user_id AND r.role_name=${len(params)})"
        # Get total count
        count_query = f"SELECT COUNT(*) FROM user_profiles {where_clause}"
        total = await conn.fetchval(count_query, *params)
        
        # Calculate pagination
        offset = (page - 1) * page_size
        total_pages = (total + page_size - 1) // page_size
        
        # Get users with pagination
        list_query = f"""
            SELECT 
                user_id, email, full_name, phone, status, account_type,
                created_at, profile_completion_percentage
            FROM user_profiles
            {where_clause}
            ORDER BY created_at DESC
            LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
        """
        params.extend([page_size, offset])
        
        rows = await conn.fetch(list_query, *params)
        
        from app.libs.managed_user_overview import relationship_counts
        relationships = await relationship_counts(conn,[row['user_id'] for row in rows])
        # Get roles for each user
        users = []
        for row in rows:
            user_roles = await conn.fetch(
                """
                SELECT r.role_name 
                FROM user_roles ur
                JOIN roles r ON ur.role_id = r.id
                WHERE ur.user_id = $1
                """,
                row['user_id']
            )
            
            users.append(UserListItem(
                **relationships.get(row['user_id'],{}),
                user_id=row['user_id'],
                email=row['email'],
                full_name=row['full_name'],
                phone=row['phone'],
                status=row['status'],
                account_type=row['account_type'],
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
                profile_completion_percentage=row['profile_completion_percentage'] or 0,
                roles=[r['role_name'] for r in user_roles]
            ))
        
        return UserListResponse(
            users=users,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages
        )
        
    finally:
        await conn.close()


@router.get("/admin/search")
async def search_users(
    user: AuthorizedUser,
    query: str = Query(..., min_length=1)
) -> UserSearchResponse:
    """
    Search users by name, email, or phone.
    Super admin only.
    """
    # Check if user is super_admin
    is_admin = await check_user_has_any_role(user.sub, ["admin", "super_admin"])
    if not is_admin:
        raise HTTPException(status_code=403, detail="Only administrators can search users")
    
    conn = await get_db_connection()
    try:
        search_pattern = f"%{query}%"
        
        rows = await conn.fetch("""
            SELECT 
                user_id, email, full_name, phone, status, account_type,
                created_at, profile_completion_percentage
            FROM user_profiles
            WHERE 
                full_name ILIKE $1
                OR email ILIKE $1
                OR phone ILIKE $1
                OR id_number ILIKE $1
            ORDER BY 
                CASE 
                    WHEN email ILIKE $1 THEN 1
                    WHEN full_name ILIKE $1 THEN 2
                    ELSE 3
                END,
                created_at DESC
            LIMIT 50
        """, search_pattern)
        
        from app.libs.managed_user_overview import relationship_counts
        relationships = await relationship_counts(conn,[row['user_id'] for row in rows])
        # Get roles for each user
        users = []
        for row in rows:
            user_roles = await conn.fetch(
                """
                SELECT r.role_name 
                FROM user_roles ur
                JOIN roles r ON ur.role_id = r.id
                WHERE ur.user_id = $1
                """,
                row['user_id']
            )
            
            users.append(UserListItem(
                **relationships.get(row['user_id'],{}),
                user_id=row['user_id'],
                email=row['email'],
                full_name=row['full_name'],
                phone=row['phone'],
                status=row['status'],
                account_type=row['account_type'],
                created_at=row['created_at'].isoformat() if row['created_at'] else None,
                profile_completion_percentage=row['profile_completion_percentage'] or 0,
                roles=[r['role_name'] for r in user_roles]
            ))
        
        return UserSearchResponse(
            users=users,
            total=len(users)
        )
        
    finally:
        await conn.close()


@router.post("/admin/{user_id}/suspend")
async def suspend_user(
    user_id: str,
    request: SuspendUserRequest,
    user: AuthorizedUser
) -> UserActionResponse:
    """
    Suspend a user account.
    Super admin only. Cannot suspend yourself.
    """
    # Check if user is super_admin
    is_admin = await check_user_has_any_role(user.sub, ["admin", "super_admin"])
    if not is_admin:
        raise HTTPException(status_code=403, detail="Only super_admin can suspend users")
    
    # Prevent self-suspension
    if user_id == user.sub:
        raise HTTPException(status_code=400, detail="Cannot suspend your own account")
    
    if not await check_user_has_role(user.sub, 'super_admin') and await check_user_has_any_role(user_id, ['admin','super_admin','staff','back_office']):
        raise HTTPException(403, 'Only a super administrator can manage an institutional account.')
    conn = await get_db_connection()
    try:
        # Check if user exists
        existing = await conn.fetchrow(
            "SELECT user_id, status FROM user_profiles WHERE user_id = $1",
            user_id
        )
        
        if not existing:
            raise HTTPException(status_code=404, detail="User not found")
        
        if existing['status'] == 'suspended':
            raise HTTPException(status_code=400, detail="User is already suspended")
        
        # Get admin's name for audit trail
        admin_profile = await conn.fetchrow(
            "SELECT full_name FROM user_profiles WHERE user_id = $1",
            user.sub
        )
        admin_name = admin_profile['full_name'] if admin_profile else 'Unknown Admin'
        
        async with conn.transaction():
            changed = await conn.fetchval(
                """UPDATE user_profiles SET status='suspended', updated_at=now()
                   WHERE user_id=$1 AND status IS NOT DISTINCT FROM $2 RETURNING user_id""",
                user_id, existing['status'],
            )
            if not changed:
                raise HTTPException(409, 'Account status changed. Reload and try again.')
            await conn.execute(
                """UPDATE platform.person SET status='suspended',updated_at=now(),version=version+1
                   WHERE id IN (SELECT person_id FROM platform.identity_mapping
                       WHERE provider='stack_auth' AND subject=$1)""", user_id,
            )
            await conn.execute(
                """INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                   VALUES($1,'user.account_suspended','user',$2,jsonb_build_object('reason',$3::text))""",
                user.sub,user_id,request.reason.strip(),
            )
        
        return UserActionResponse(
            success=True,
            message="User suspended successfully"
        )
        
    finally:
        await conn.close()


@router.post("/admin/{user_id}/reactivate")
async def reactivate_user(
    user_id: str,
    user: AuthorizedUser
) -> UserActionResponse:
    """
    Reactivate a suspended user account.
    Super admin only.
    """
    # Check if user is super_admin
    is_admin = await check_user_has_any_role(user.sub, ["admin", "super_admin"])
    if not is_admin:
        raise HTTPException(status_code=403, detail="Only super_admin can reactivate users")
    
    if not await check_user_has_role(user.sub, 'super_admin') and await check_user_has_any_role(user_id, ['admin','super_admin','staff','back_office']):
        raise HTTPException(403, 'Only a super administrator can manage an institutional account.')
    conn = await get_db_connection()
    try:
        # Check if user exists
        existing = await conn.fetchrow(
            "SELECT user_id, status FROM user_profiles WHERE user_id = $1",
            user_id
        )
        
        if not existing:
            raise HTTPException(status_code=404, detail="User not found")
        
        if existing['status'] != 'suspended':
            raise HTTPException(status_code=400, detail="User is not suspended")
        
        async with conn.transaction():
            changed = await conn.fetchval(
                """UPDATE user_profiles SET status='active', updated_at=now()
                   WHERE user_id=$1 AND status IS NOT DISTINCT FROM $2 RETURNING user_id""",
                user_id, existing['status'],
            )
            if not changed:
                raise HTTPException(409, 'Account status changed. Reload and try again.')
            await conn.execute(
                """UPDATE platform.person SET status='active',updated_at=now(),version=version+1
                   WHERE id IN (SELECT person_id FROM platform.identity_mapping
                       WHERE provider='stack_auth' AND subject=$1)""", user_id,
            )
            await conn.execute(
                """INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                   VALUES($1,'user.account_reactivated','user',$2,jsonb_build_object('reason',$3::text))""",
                user.sub,user_id,'Account reactivated',
            )
        
        return UserActionResponse(
            success=True,
            message="User reactivated successfully"
        )
        
    finally:
        await conn.close()


@router.post("/admin/{user_id}/send-profile-reminder")
async def send_profile_completion_reminder(
    user_id: str,
    user: AuthorizedUser
) -> UserActionResponse:
    """
    Send profile completion reminder to a user.
    Super admin only.
    """
    # Check if user is super_admin
    is_admin = await check_user_has_role(user.sub, "super_admin")
    if not is_admin:
        raise HTTPException(status_code=403, detail="Only super_admin can send reminders")
    
    conn = await get_db_connection()
    try:
        # Get user details
        user_profile = await conn.fetchrow("""
            SELECT email, full_name, profile_completion_percentage
            FROM user_profiles
            WHERE user_id = $1
        """, user_id)
        
        if not user_profile:
            raise HTTPException(status_code=404, detail="User not found")
        
        # Check if profile is incomplete
        if user_profile['profile_completion_percentage'] >= 100:
            raise HTTPException(status_code=400, detail="User profile is already complete")
        
        # Send email reminder (integrate with your email service)
        # For now, just log it
        print(f"📧 Profile completion reminder sent to {user_profile['email']} (User: {user_id})")
        
        # Write to outbox for email processing
        await write_to_outbox(
            conn=conn,
            aggregate_type=AggregateType.USER,
            aggregate_id=user_id,
            event_type=EventType.PROFILE_REMINDER_SENT,
            payload={
                "user_id": user_id,
                "email": user_profile['email'],
                "full_name": user_profile['full_name'],
                "completion_percentage": user_profile['profile_completion_percentage'],
                "sent_by": user.sub,
                "sent_at": datetime.now(timezone.utc).isoformat()
            }
        )
        
        return UserActionResponse(
            success=True,
            message="Profile completion reminder sent successfully"
        )
        
    finally:
        await conn.close()


class ManagedProfileUpdate(BaseModel):
    version: int = Field(ge=1)
    full_name: str = Field(min_length=1, max_length=150)
    phone: str = Field(max_length=30)
    country: str = Field(max_length=100)


@router.patch('/admin/{user_id}/profile')
async def manage_profile(user_id: str, body: ManagedProfileUpdate, user: AuthorizedUser):
    if not await check_user_has_any_role(user.sub, ['admin', 'super_admin']):
        raise HTTPException(403, 'Administrator access is required.')
    super_admin = await check_user_has_role(user.sub, 'super_admin')
    if not super_admin and await check_user_has_any_role(user_id, ['admin', 'super_admin', 'staff', 'back_office']):
        raise HTTPException(403, 'Only a super administrator can edit an institutional account.')
    conn = await get_db_connection()
    try:
        async with conn.transaction():
            changed = await conn.fetchrow(
                """UPDATE user_profiles SET full_name=$2,phone=$3,country=$4,
                   version=version+1,updated_at=now() WHERE user_id=$1 AND version=$5
                   RETURNING user_id,version""",
                user_id,body.full_name.strip(),body.phone.strip(),body.country.strip(),body.version,
            )
            if not changed:
                raise HTTPException(409, 'This profile changed. Reload it before saving.')
            await conn.execute(
                """UPDATE platform.person SET display_name=$2,version=version+1,updated_at=now()
                   WHERE id IN (SELECT person_id FROM platform.identity_mapping WHERE subject=$1 AND provider='stack_auth')""",
                user_id,body.full_name.strip(),
            )
            await conn.execute(
                """INSERT INTO platform.audit_log(actor,action,target_type,target_id,detail)
                   VALUES($1,'user.profile_updated_by_admin','user',$2,'{}'::jsonb)""",user.sub,user_id,
            )
            return dict(changed)
    finally:
        await conn.close()


@router.get('/admin/{user_id}/editable-profile')
async def managed_profile(user_id: str, user: AuthorizedUser):
    if not await check_user_has_any_role(user.sub, ['admin','super_admin']):
        raise HTTPException(403, 'Administrator access is required.')
    conn=await get_db_connection()
    try:
        row=await conn.fetchrow('SELECT user_id,full_name,email,phone,country,version FROM user_profiles WHERE user_id=$1',user_id)
        if not row:
            raise HTTPException(404,'User not found.')
        matches = await conn.fetch(
            """SELECT user_id,full_name,email FROM user_profiles
               WHERE user_id<>$1 AND (lower(email)=lower($2)
                   OR ($3::text <> '' AND regexp_replace(coalesce(phone,''),'[^0-9]','','g')=$3))
               ORDER BY user_id LIMIT 10""",
            user_id,row['email'],re.sub(r'[^0-9]','',row['phone'] or ''),
        )
        return {**dict(row), 'possible_duplicates': [dict(match) for match in matches]}
    finally:
        await conn.close()


@router.get('/admin/summary')
async def user_summary(user: AuthorizedUser):
    if not await check_user_has_any_role(user.sub,['admin','super_admin']):
        raise HTTPException(403,'Administrator access is required.')
    conn=await get_db_connection()
    try:
        row=await conn.fetchrow("""SELECT count(*) AS total,
            count(*) FILTER (WHERE status='active') AS active,
            count(*) FILTER (WHERE status='suspended') AS suspended FROM user_profiles""")
        return dict(row)
    finally:
        await conn.close()

@router.get('/admin/{user_id}/overview')
async def managed_user_overview(user_id: str, user: AuthorizedUser):
    if not await check_user_has_any_role(user.sub, ['admin','super_admin']):
        raise HTTPException(403,'Administrator access is required to view a full profile.')
    from app.libs.managed_user_overview import user_overview
    from fastapi.responses import JSONResponse
    from fastapi.encoders import jsonable_encoder
    conn=await get_db_connection()
    try:
        overview=await user_overview(conn,user_id)
        if overview is None:
            raise HTTPException(404,'User not found.')
        return JSONResponse(jsonable_encoder(overview),headers={'Cache-Control':'private, no-store'})
    finally:
        await conn.close()
