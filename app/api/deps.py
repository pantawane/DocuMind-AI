"""FastAPI dependency providers.

Routes continue to read module-level ``settings`` (the pilot tests patch
``app.api.routes.settings`` directly). This dependency is available for new
endpoints and for testing with overridden configuration.
"""

import asyncio
import logging
from collections import deque
from time import monotonic
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from pydantic_settings import SettingsError

from app.auth.supabase import SupabaseAuth, VerificationUnavailable, invalid_credentials
from app.auth.tokens import AuthenticatedPrincipal, verify_access_token
from app.core.config import get_auth_settings, get_settings
from app.core.exceptions import AuthenticationError, ConfigurationError
from app.observability.tracing import error_category_var
from app.services.security_audit import AuditEvent, security_audit

logger = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False, bearerFormat="JWT")
_Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]


def get_settings_dependency():
    """Provide the cached application settings to a route handler."""
    return get_settings()


def _auth_client(request: Request) -> SupabaseAuth:
    # Called on the worker event loop, with no await between lookup and creation.
    state = request.app.state
    if not hasattr(state, "supabase_auth"):
        state.supabase_auth = SupabaseAuth(get_auth_settings())
    return state.supabase_auth


class RequestBudget:
    """Single event loop, per worker. Only the ASGI peer address is trusted."""

    def __init__(self):
        self.recent = deque()
        self.counts = {}

    def admit(self, peer: str) -> bool:
        now = monotonic()
        while self.recent and now - self.recent[0][0] >= 60:
            _, old = self.recent.popleft()
            self.counts[old] -= 1
            if not self.counts[old]:
                del self.counts[old]
        if len(self.recent) >= 600 or self.counts.get(peer, 0) >= 120:
            return False
        self.recent.append((now, peer))
        self.counts[peer] = self.counts.get(peer, 0) + 1
        return True


async def _authenticate(
    request: Request, credentials: HTTPAuthorizationCredentials | None, *, current_session: bool
) -> AuthenticatedPrincipal:
    state = request.app.state
    if not hasattr(state, "auth_budget"):
        state.auth_budget = RequestBudget()
    if not state.auth_budget.admit(request.client.host if request.client else "unknown"):
        security_audit.record(AuditEvent.RATE_LIMITED)
        raise HTTPException(429, "Too many requests", headers={"Retry-After": "60"})
    try:
        if credentials is None or len(request.headers.getlist("authorization")) != 1:
            raise invalid_credentials()
        return await asyncio.wait_for(
            verify_access_token(credentials.credentials, _auth_client(request),
                                current_session=current_session),
            timeout=10,
        )
    except AuthenticationError:
        error_category_var.set("auth.invalid")
        security_audit.record(AuditEvent.SESSION_DENIED if current_session else AuditEvent.TOKEN_REJECTED)
        raise HTTPException(
            status_code=401, detail="Invalid or missing access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    except (asyncio.TimeoutError, ConfigurationError, ValidationError, SettingsError, VerificationUnavailable):
        error_category_var.set("auth.unavailable")
        logger.warning("Access token verification unavailable")
        raise HTTPException(status_code=503, detail="Authentication unavailable") from None


async def get_authenticated_principal(
    request: Request, credentials: _Credentials
) -> AuthenticatedPrincipal:
    """Require a locally verified, non-anonymous user access token."""
    return await _authenticate(request, credentials, current_session=False)


async def require_current_session(
    request: Request, credentials: _Credentials
) -> AuthenticatedPrincipal:
    """For sensitive operations, additionally check the session with Supabase Auth."""
    return await _authenticate(request, credentials, current_session=True)
