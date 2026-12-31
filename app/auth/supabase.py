"""Bounded Supabase Auth requests and a per-worker public signing key cache."""

import asyncio
import json
import re
from time import monotonic
from typing import Any
from uuid import UUID

import httpx
import jwt

from app.core.config import AuthSettings, require_auth_configured
from app.core.exceptions import AuthenticationError, DocuMindError

MAX_RESPONSE_BYTES = 64 * 1024
MAX_KEYS = 16
REFRESH_INTERVAL = 30
KEY_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
_SESSION_ERRORS = {
    "bad_jwt", "session_not_found", "session_expired", "user_not_found", "user_banned",
}


class VerificationUnavailable(DocuMindError):
    def __init__(self) -> None:
        super().__init__("Authentication unavailable", "auth.unavailable", status_code=503)


def invalid_credentials() -> AuthenticationError:
    return AuthenticationError("Invalid or missing access token", "auth.invalid")


async def _read_json(response: httpx.Response) -> dict[str, Any]:
    # Never decompress an unbounded response before checking the size.
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise VerificationUnavailable()
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
            raise VerificationUnavailable()
        body.extend(chunk)
    data = json.loads(body)
    if not isinstance(data, dict):
        raise VerificationUnavailable()
    return data


def _signing_keys(data: dict[str, Any], algorithm: str) -> dict[str, jwt.PyJWK]:
    keys = data.get("keys")
    if not isinstance(keys, list) or not 1 <= len(keys) <= MAX_KEYS:
        raise VerificationUnavailable()
    result = {}
    seen: set[str] = set()
    for key in keys:
        if not isinstance(key, dict):
            raise VerificationUnavailable()
        kid = key.get("kid")
        if not isinstance(kid, str) or not KEY_ID.fullmatch(kid) or kid in seen:
            raise VerificationUnavailable()
        seen.add(kid)
        if (key.get("kty") != "EC" or key.get("crv") != "P-256"
                or key.get("alg", algorithm) != algorithm or key.get("use", "sig") != "sig"
                or key.get("key_ops", ["verify"]) != ["verify"] or "d" in key):
            continue
        if not all(isinstance(key.get(c), str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", key[c])
                   for c in ("x", "y")):
            raise VerificationUnavailable()
        try:
            result[kid] = jwt.PyJWK.from_dict(key, algorithm=algorithm)
        except (jwt.PyJWTError, ValueError, TypeError):
            raise VerificationUnavailable() from None
    if not result:
        raise VerificationUnavailable()
    return result


class SupabaseAuth:
    """One instance per FastAPI worker. No token, user or session cache."""

    def __init__(
        self, settings: AuthSettings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        require_auth_configured(settings)
        self.settings = settings
        self._transport = transport
        self._keys: dict[str, jwt.PyJWK] = {}
        self._expires = 0.0
        self._retry_after = 0.0
        self._failed = False
        self._lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(8)

    async def _request(self, url: str, headers: dict[str, str]) -> dict[str, Any]:
        async with httpx.AsyncClient(
            timeout=self.settings.auth_http_timeout, trust_env=False, follow_redirects=False,
            transport=self._transport, headers={"Accept-Encoding": "identity"},
        ) as client:
            async with client.stream("GET", url, headers=headers) as response:
                if response.status_code == 200:
                    return await _read_json(response)
                if "Authorization" in headers and response.status_code in (400, 401, 403, 404):
                    # A bad project API key or gateway failure isn't a user denial.
                    error = await _read_json(response)
                    code = error.get("error_code", response.headers.get("x-sb-error-code"))
                    if isinstance(code, str) and code in _SESSION_ERRORS:
                        raise invalid_credentials()
                raise VerificationUnavailable()

    async def _get(self, url: str, headers: dict[str, str]) -> dict[str, Any]:
        try:
            # HTTPX timeouts bound each I/O phase. Also cap the whole exchange.
            if self._slots.locked():
                raise VerificationUnavailable()
            async with self._slots:
                return await asyncio.wait_for(
                    self._request(url, headers), timeout=self.settings.auth_http_timeout
                )
        except (asyncio.TimeoutError, httpx.HTTPError, OSError, ValueError, RecursionError):
            raise VerificationUnavailable() from None

    async def _refresh(self) -> None:
        self._failed = True
        try:
            data = await self._get(self.settings.supabase_jwks_url, {})
            keys = _signing_keys(data, self.settings.supabase_jwt_algorithm)
        finally:
            # Includes outages and cancellations. Never retain attacker-supplied IDs.
            self._retry_after = monotonic() + REFRESH_INTERVAL
        self._keys = keys
        self._expires = monotonic() + min(600, self.settings.auth_jwks_cache_seconds)
        self._failed = False

    async def signing_key(self, kid: str) -> jwt.PyJWK:
        if monotonic() < self._expires and kid in self._keys:
            return self._keys[kid]
        async with self._lock:
            now = monotonic()
            if now < self._expires and kid in self._keys:
                return self._keys[kid]
            if now < self._retry_after:
                if self._failed or now >= self._expires:
                    raise VerificationUnavailable()
                raise invalid_credentials()

            cold = not self._keys
            await self._refresh()
            if kid not in self._keys:
                raise invalid_credentials()
            if cold:
                # Allow one immediate rotation after a successful initial lookup.
                self._retry_after = 0.0
            return self._keys[kid]

    async def check_session(self, token: str, user_id: UUID) -> None:
        """Ask Auth about this exact signed session. Never use a privileged key."""
        key = self.settings.supabase_publishable_key
        value = key.get_secret_value() if key else ""
        if not re.fullmatch(r"sb_publishable_[A-Za-z0-9_-]{1,256}", value):
            raise VerificationUnavailable()
        user = await self._get(
            self.settings.supabase_jwt_issuer + "/user",
            {"apikey": value, "Authorization": f"Bearer {token}"},
        )
        if not isinstance(user.get("id"), str) or type(user.get("is_anonymous")) is not bool:
            raise VerificationUnavailable()
        if user["id"] != str(user_id) or user["is_anonymous"]:
            raise invalid_credentials()
