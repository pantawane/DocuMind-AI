"""Authenticate first-party Supabase user access tokens only."""

from dataclasses import dataclass, field
from time import monotonic, time
from typing import Any
from uuid import UUID

import jwt

from app.auth.supabase import KEY_ID, SupabaseAuth, invalid_credentials

_REQUIRED = ("iss", "aud", "sub", "exp", "iat", "session_id", "aal", "role", "is_anonymous")


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    user_id: UUID = field(repr=False)


@dataclass(frozen=True, slots=True)
class CurrentSession(AuthenticatedPrincipal):
    expires_at: int = field(repr=False)
    checked_at: float = field(repr=False)


def ensure_fresh(principal: AuthenticatedPrincipal) -> None:
    # Stale requests must retry with a new online check outside the transaction.
    if (not isinstance(principal, CurrentSession) or time() >= principal.expires_at
            or monotonic() - principal.checked_at >= 5):
        raise invalid_credentials()


def _key_id(token: str, algorithm: str) -> str:
    if not 0 < len(token) <= 16384 or not token.isascii() or "=" in token:
        raise invalid_credentials()
    parts = token.split(".", 2)
    if len(parts) != 3 or not all(parts):
        raise invalid_credentials()
    header = jwt.get_unverified_header(token)
    kid = header.get("kid")
    if (header.get("alg") != algorithm or header.get("typ") != "JWT"
            or not isinstance(kid, str) or not KEY_ID.fullmatch(kid)
            or header.keys() - {"alg", "typ", "kid"}):
        raise invalid_credentials()
    return kid


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise invalid_credentials()
    result = UUID(value)
    if not result.int or str(result) != value.lower():
        raise invalid_credentials()
    return result


def _principal(claims: dict[str, Any]) -> AuthenticatedPrincipal:
    # PyJWT accepts integer-like strings. Supabase emits actual NumericDates.
    for name in ("iat", "exp", "nbf"):
        if name in claims and (type(claims[name]) is not int or claims[name] < 0):
            raise invalid_credentials()
    if (claims["role"] != "authenticated" or claims["is_anonymous"] is not False
            or claims["aal"] not in ("aal1", "aal2")
            or "ref" in claims or "client_id" in claims):
        raise invalid_credentials()
    # Supabase normally omits a payload token-type marker.
    for name in ("token_type", "token_use", "type", "typ"):
        if name in claims and claims[name] not in ("access", "access_token"):
            raise invalid_credentials()
    _uuid(claims["session_id"])
    return AuthenticatedPrincipal(_uuid(claims["sub"]))


async def verify_access_token(
    token: str, auth: SupabaseAuth, *, current_session: bool = False
) -> AuthenticatedPrincipal:
    settings = auth.settings
    algorithm = settings.supabase_jwt_algorithm
    try:
        kid = _key_id(token, algorithm)
        key = await auth.signing_key(kid)
        claims = jwt.decode(
            token, key, algorithms=[algorithm], issuer=settings.supabase_jwt_issuer,
            audience=settings.supabase_jwt_audience,
            options={"require": list(_REQUIRED), "strict_aud": True},
        )
        principal = _principal(claims)
    except (jwt.InvalidTokenError, ValueError, TypeError, RecursionError, OverflowError):
        raise invalid_credentials() from None
    if current_session:
        await auth.check_session(token, principal.user_id)
        principal = CurrentSession(principal.user_id, claims["exp"], monotonic())
        ensure_fresh(principal)
    return principal
