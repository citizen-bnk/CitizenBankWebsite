"""Verifies the bearer token (Stack Auth or Firebase, via the provider's published keys) and yields the signed-in user.

The providers allowed are those listed in app.state.auth_configs (built in main.py from AUTH_PROVIDERS).
"""
import functools
from http import HTTPStatus
from typing import Annotated, Callable
import jwt
from fastapi import Depends, HTTPException, WebSocket, WebSocketException, status
from fastapi.requests import HTTPConnection
from jwt import PyJWKClient
from pydantic import BaseModel
from starlette.requests import Request


class AuthConfig(BaseModel):
    issuer: str
    jwks_url: str
    audience: str | None = None
    audiences: tuple[str, ...] = ()


class User(BaseModel):
    # The subject, or user ID, from the authenticated token
    sub: str

    # Optional extra user data
    iss: str | None = None
    user_id: str | None = None
    name: str | None = None
    picture: str | None = None
    email: str | None = None
    email_verified: bool = False


def get_auth_configs(request: HTTPConnection) -> list[AuthConfig]:
    auth_configs: list[AuthConfig] | None = request.app.state.auth_configs

    if auth_configs is None or len(auth_configs) == 0:
        raise HTTPException(
            status_code=HTTPStatus.UNAUTHORIZED, detail="No auth config"
        )
    return auth_configs


AuthConfigsDep = Annotated[list[AuthConfig], Depends(get_auth_configs)]


async def get_authorized_user(
    request: HTTPConnection,
    auth_configs: AuthConfigsDep,
) -> User:
    try:
        if isinstance(request, WebSocket):
            user = authorize_websocket(request, auth_configs)
        elif isinstance(request, Request):
            user = authorize_request(request, auth_configs)
        else:
            raise ValueError("Unexpected request type")

        if user is not None:
            await enforce_account_status(user.sub)
            if isinstance(request, Request):
                if request.url.path != '/api/platform/account-dormancy':
                    await enforce_account_dormancy(user.sub)
                if investment_path(request.url.path):
                    await enforce_investment_access(user.sub)
                user = await hydrate_stack_identity(user, request)
                from app.libs.investor_accounts import activate_imported_investor
                await activate_imported_investor(user)
            return user
        print("Request authentication returned no user")
    except HTTPException:
        raise
    except Exception as e:
        print(f"Request authentication failed: {e}")

    if isinstance(request, WebSocket):
        raise WebSocketException(
            code=status.WS_1008_POLICY_VIOLATION, reason="Not authenticated"
        )
    else:
        raise HTTPException(
            status_code=HTTPStatus.UNAUTHORIZED, detail="Not authenticated"
        )


AuthorizedUser = Annotated[User, Depends(get_authorized_user)]


async def enforce_account_dormancy(subject: str) -> None:
    from app.libs.account_dormancy import status as dormancy_status
    try:
        state=await dormancy_status(subject)
    except Exception:
        raise HTTPException(503, 'Account access could not be checked. Retry.') from None
    if state['restricted']:
        raise HTTPException(423, {'code':'ACCOUNT_DORMANT','message':'Your account is dormant. Request reactivation to continue.',
            'recovery_url':'https://citizenbank.co.ls/account-dormancy'})


def investment_path(path: str) -> bool:
    # Administrative and recovery endpoints remain available to authorised actors.
    prefixes=('/api/subscriptions/core/', '/api/portfolio/', '/api/platform/investor-safe-documents',
              '/api/platform/signing-packs', '/api/platform/my-beneficiaries')
    return any(path.startswith(prefix) for prefix in prefixes)


async def enforce_investment_access(subject: str) -> None:
    from app.libs.database import db_connection
    from app.libs.payment_arrangements import dormant
    try:
        async with db_connection() as conn:
            blocked=await dormant(conn,subject)
    except Exception:
        raise HTTPException(503, 'Investment access could not be checked. Retry.') from None
    if blocked:
        raise HTTPException(403, {'code':'INVESTMENT_DORMANT',
            'message':'Your investment access is dormant. You can request reactivation.'})


@functools.cache
def get_jwks_client(url: str):
    """Reuse client cached by its url, client caches keys by default."""
    return PyJWKClient(url, cache_keys=True)


def get_signing_key(url: str, token: str) -> tuple[str, str]:
    client = get_jwks_client(url)
    signing_key = client.get_signing_key_from_jwt(token)
    key = signing_key.key
    alg = signing_key.algorithm_name
    if alg not in ("RS256", "ES256"):
        raise ValueError(f"Unsupported signing algorithm: {alg}")
    return (key, alg)


def authorize_websocket(
    request: WebSocket,
    auth_configs: list[AuthConfig],
) -> User | None:
    # Parse Sec-Websocket-Protocol
    header = "Sec-Websocket-Protocol"
    sep = ","
    prefix = "Authorization.Bearer."
    protocols_header = request.headers.get(header)
    protocols = (
        [h.strip() for h in protocols_header.split(sep)] if protocols_header else []
    )

    token: str | None = None
    for p in protocols:
        if p.startswith(prefix):
            token = p.removeprefix(prefix)
            break

    if not token:
        print(f"Missing bearer {prefix}.<token> in protocols")
        return None

    return authorize_token(token, auth_configs)


def authorize_request(
    request: Request,
    auth_configs: list[AuthConfig],
) -> User | None:
    auth_header = request.headers.get("authorization")
    if not auth_header:
        print("Missing header 'authorization'")
        return None

    token = auth_header.startswith("Bearer ") and auth_header.removeprefix("Bearer ")
    if not token:
        print("Missing bearer token in 'authorization'")
        return None

    return authorize_token(token, auth_configs)


def authorize_token(
    token: str,
    auth_configs: list[AuthConfig],
) -> User | None:
    # Partially parse token without verification to get issuer and audience
    try:
        unverified_payload = jwt.decode(
            token,
            options={
                "verify_signature": False,
                "verify_aud": False,
                "verify_iss": False,
            },
        )
        token_iss: str | None = unverified_payload.get("iss")
        token_aud: str | None = unverified_payload.get("aud")
    except Exception as e:
        print(f"Failed to decode token: {e}")
        return None

    # Try to validate with each auth config
    for auth_config in auth_configs:
        # Check if issuer matches
        if token_iss != auth_config.issuer:
            continue

        # Determine expected audience
        audiences: tuple[str, ...] = (
            (auth_config.audience,) if auth_config.audience is not None else auth_config.audiences
        )
        
        if token_aud not in audiences:
            print(f"Audience mismatch: {token_aud} not in {audiences}")
            continue

        # Validate token with full verification
        try:
            key, alg = get_signing_key(auth_config.jwks_url, token)
        except Exception as e:
            print(f"Failed to get signing key: {e}")
            continue

        try:
            payload = jwt.decode(
                token,
                key=key,
                algorithms=[alg],
                audience=token_aud,
            )
        except jwt.PyJWTError as e:
            print(f"Failed to decode and validate token: {e}")
            continue

        # Parse user from payload
        try:
            user = User.model_validate(payload)
            return user
        except Exception as e:
            print(f"Failed to parse token payload: {e}")
            continue

    print("Failed to validate authorization token with any auth config")
    return None


async def enforce_account_status(subject: str) -> None:
    """A valid provider token cannot bypass a suspended Citizen account."""
    import os
    import asyncpg
    url = os.environ.get('DATABASE_URL_PROD') or os.environ.get('DATABASE_URL')
    if not url:
        if os.environ.get('APP_ENV') == 'production':
            raise HTTPException(503, 'Account status could not be verified. Retry.')
        return
    try:
        conn = await asyncpg.connect(url, timeout=5, statement_cache_size=0)
        try:
            state = await conn.fetchval('SELECT status FROM user_profiles WHERE user_id=$1', subject)
        finally:
            await conn.close()
    except Exception:
        raise HTTPException(503, 'Account status could not be verified. Retry.') from None
    if state in ('suspended','closed','deleted'):
        raise HTTPException(403, 'This account is restricted. Contact Citizen support.')


async def hydrate_stack_identity(user: User, request: Request) -> User:
    """Resolve provider profile claims omitted from Stack access tokens."""
    if not user.iss or not user.iss.startswith('https://api.stack-auth.com/api/v1/projects/'):
        return user
    from main import get_stack_auth_config
    import httpx
    config = get_stack_auth_config() or {}
    if user.iss != 'https://api.stack-auth.com/api/v1/projects/' + config.get('projectId', ''):
        raise HTTPException(401, 'Citizen identity project does not match this sign-in.')
    if user.email and user.name and user.email_verified:
        return user
    token = request.headers.get('authorization', '').removeprefix('Bearer ')
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.get('https://api.stack-auth.com/api/v1/users/me', headers={
                'x-stack-project-id': config['projectId'],
                'x-stack-publishable-client-key': config['publishableClientKey'],
                'x-stack-access-type': 'client',
                'x-stack-access-token': token,
            })
            response.raise_for_status()
            identity = response.json()
        if identity.get('id') != user.sub or not identity.get('primary_email'):
            raise ValueError('Identity mismatch')
        return user.model_copy(update={
            'email': identity['primary_email'].strip().lower(),
            'name': identity.get('display_name') or user.name,
            'email_verified': identity.get('primary_email_verified') is True,
        })
    except (httpx.HTTPError, ValueError, KeyError):
        raise HTTPException(503, 'Your Citizen identity could not be loaded. Retry sign-in.') from None
