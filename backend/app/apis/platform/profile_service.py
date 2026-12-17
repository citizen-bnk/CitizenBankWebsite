"""Server-to-server view of the canonical Citizen person and shared contact profile."""
import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import time
from datetime import date

from fastapi import HTTPException, Request

from app.libs.database import db_connection
from app.libs.basic_profile import ensure_basic_profile

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
FIELDS = {
    "full_name": 150, "phone": 30, "country": 100, "street_address": 300,
    "city": 100, "employer": 100, "occupation": 100, "bio": 2000,
    "source_of_funds": 300, "investor_type": 100, "investment_purpose": 300,
    "identity_type": 30, "id_country_of_issue": 100, "id_number": 100,
    "nationality": 100, "date_of_birth": 10, "state_province": 100,
    "postal_code": 30, "linkedin_profile": 300,
}


def verify_profile_proof(token: str, method: str, body: bytes, secret: str, now: int | None = None, *, purpose: str = "profile") -> str:
    """Match Core's short-lived HMAC proof without trusting caller-supplied person IDs."""
    if len(secret) < 32 or len(token) > 2000 or token.count(".") != 1:
        raise HTTPException(401, "Profile proof rejected")
    encoded, signature = token.split(".")
    try:
        expected = hmac.new(secret.encode(), encoded.encode(), hashlib.sha256).digest()
        supplied = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
        if not hmac.compare_digest(expected, supplied):
            raise ValueError("signature")
        payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        now = now or int(time.time())
        issued, expires = payload["iat"], payload["exp"]
        if (payload.get("use") != purpose or not UUID.fullmatch(payload.get("sub", ""))
                or payload.get("method") != method or payload.get("body") != hashlib.sha256(body).hexdigest()
                or type(issued) is not int or type(expires) is not int or issued > now + 5
                or issued < now - 35 or expires <= now or expires - issued > 30 or expires <= issued):
            raise ValueError("claims")
        return payload["sub"]
    except (ValueError, KeyError, TypeError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError):
        raise HTTPException(401, "Profile proof rejected") from None


async def profile_service(request: Request, by_subject: bool = False) -> dict:
    body = await request.body() if request.method == "PATCH" else b""
    if len(body) > 16000:
        raise HTTPException(422, "Profile update is too large")
    person_id = verify_profile_proof(
        request.headers.get("x-citizen-profile-token", ""), request.method, body,
        os.environ.get("PROFILE_SERVICE_SECRET", ""),
    )
    async with db_connection() as conn:
        identity_filter = "m.subject=$1" if by_subject else "p.id=$1"
        person = await conn.fetchrow(
            f"""SELECT p.id, p.display_name, p.primary_email, p.status, m.subject
               FROM platform.person p JOIN platform.identity_mapping m ON m.person_id=p.id
               WHERE {identity_filter} AND m.provider='stack_auth' AND m.status='verified'""",
            person_id,
        )
        if not person:
            raise HTTPException(404, "Profile is unavailable")
        if person["status"] != "active":
            raise HTTPException(403, "Account access is restricted")
        person_id = str(person["id"])
        subject = person["subject"]
        from app.libs.account_dormancy import active_restrictions
        if await active_restrictions(conn,subject):
            raise HTTPException(423, {'code':'ACCOUNT_DORMANT','message':'Account reactivation is required.',
                'recovery_url':'https://citizenbank.co.ls/account-dormancy'})
        await ensure_basic_profile(conn, subject, person["primary_email"], person["display_name"])
        if request.method == "PATCH":
            try:
                update = json.loads(body)
                if not isinstance(update, dict) or set(update) - (FIELDS.keys() | {"version"}):
                    raise ValueError()
                version = update.pop("version")
                if type(version) is not int or version < 1 or any(
                    not isinstance(value, str) or len(value) > FIELDS[key]
                    for key, value in update.items()
                ):
                    raise ValueError()
                if 'date_of_birth' in update:
                    update['date_of_birth'] = date.fromisoformat(update['date_of_birth']) if update['date_of_birth'] else None
            except (ValueError, TypeError, KeyError):
                raise HTTPException(422, "Invalid profile update") from None
            async with conn.transaction():
                current = await conn.fetchrow("SELECT version FROM user_profiles WHERE user_id=$1 FOR UPDATE", subject)
                if not current or current["version"] != version:
                    raise HTTPException(409, "Profile changed. Reload before saving")
                if update:
                    fields = list(update)
                    assignments = ", ".join(f"{key}=${i + 2}" for i, key in enumerate(fields))
                    await conn.execute(
                        f"UPDATE user_profiles SET {assignments}, version=version+1 WHERE user_id=$1",
                        subject, *(update[key] for key in fields),
                    )
                    if "full_name" in update:
                        await conn.execute("UPDATE platform.person SET display_name=$2, version=version+1, updated_at=now() WHERE id=$1", person_id, update["full_name"])
        profile = await conn.fetchrow(
            """SELECT full_name, phone, country, street_address, city, employer,
                      occupation, bio, source_of_funds, investor_type,
                      investment_purpose, identity_type,id_country_of_issue,id_number,nationality,date_of_birth,
                      state_province,postal_code,linkedin_profile,version FROM user_profiles WHERE user_id=$1""", subject,
        )
        roles = await conn.fetch(
            """SELECT r.role_name FROM user_roles ur JOIN roles r ON r.id=ur.role_id
               WHERE ur.user_id=$1""", subject,
        )
        cutoff = await conn.fetchval(
            """SELECT max(occurred_at) FROM platform.audit_log
               WHERE target_type='user' AND target_id=$1
               AND action IN ('user.account_suspended','user.account_reactivated')""", subject,
        )
        return {
            "linked": True, "person_id": str(person["id"]), "provider_subject": subject, "scope": "live",
            "email": person["primary_email"] or "", "roles": [row["role_name"] for row in roles],
            "credentials_revoked_before": cutoff.isoformat() if cutoff else None,
            "profile": dict(profile) if profile else {"full_name": person["display_name"] or "", "version": 1},
        }


async def link_identity(request: Request) -> dict:
    """Provision only the provider subject authenticated by a trusted server."""
    from app.libs.platform_people import ensure_person
    body = await request.body()
    if len(body) > 2000:
        raise HTTPException(422, "Identity request is too large")
    subject = verify_profile_proof(request.headers.get("x-citizen-profile-token", ""),
        "POST", body, os.environ.get("PROFILE_SERVICE_SECRET", ""), purpose="identity-link")
    try:
        data = json.loads(body)
        email = data["email"].strip().lower()
        name = (data.get("name") or email).strip()
        if data.get("verified") is not True or len(email) > 254 or "@" not in email or len(name) > 150:
            raise ValueError()
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(422, "A verified provider email is required") from None
    async with db_connection() as conn:
        async with conn.transaction():
            existing = await conn.fetchrow("SELECT email,status FROM user_profiles WHERE user_id=$1 FOR UPDATE", subject)
            if existing and existing["status"] != "active":
                raise HTTPException(403, "Account access is restricted")
            if existing and (existing["email"] or "").strip().lower() != email:
                raise HTTPException(409, "Account email requires reconciliation")
            await ensure_basic_profile(conn, subject, email, name)
            await conn.execute("UPDATE user_profiles SET email_verified=true WHERE user_id=$1 AND NOT email_verified", subject)
            person = await ensure_person(conn, subject)
            status = await conn.fetchval("SELECT status FROM platform.person WHERE id=$1", __import__('uuid').UUID(person["person_id"]))
            if status != "active":
                raise HTTPException(403, "Account access is restricted")
            return {"linked": True, "person_id": person["person_id"], "roles": person["roles"]}
