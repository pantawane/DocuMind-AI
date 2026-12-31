"""Phase 4.4. All HTTP exchanges use in-process transports and disposable keys."""

import asyncio
from dataclasses import FrozenInstanceError, fields
import json
import os
import time
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import Depends, FastAPI
from jwt.algorithms import ECAlgorithm

from app.api.deps import get_authenticated_principal, require_current_session
from app.auth.supabase import MAX_KEYS, MAX_RESPONSE_BYTES, SupabaseAuth
from app.auth.tokens import AuthenticatedPrincipal
from app.core.config import AuthSettings

ORIGIN = "https://project.invalid"
ISSUER = ORIGIN + "/auth/v1"
JWKS = ISSUER + "/.well-known/jwks.json"
PUBLISHABLE = "sb_publishable_test_only"


def public_key(private, kid="primary"):
    key = ECAlgorithm.to_jwk(private.public_key(), as_dict=True)
    return dict(key, kid=kid, alg="ES256", use="sig", key_ops=["verify"])


class TokenTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        self.now = int(time.time())
        self.clock = 1000
        clock = patch("app.auth.supabase.monotonic", side_effect=lambda: self.clock)
        clock.start()
        self.addCleanup(clock.stop)
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.key = public_key(self.private)
        self.claims = {
            "iss": ISSUER, "aud": "authenticated", "sub": str(uuid4()),
            "iat": self.now - 5, "exp": self.now + 300, "session_id": str(uuid4()),
            "role": "authenticated", "aal": "aal1", "is_anonymous": False,
            "email": "private@example.invalid", "phone": "",
            "user_metadata": {"role": "org_admin", "sub": str(uuid4())},
        }
        self.jwks = httpx.Response(200, json={"keys": [self.key]})
        self.user = httpx.Response(200, json={"id": self.claims["sub"], "is_anonymous": False})
        self.calls = []
        self.accepted = []
        self.app = FastAPI()
        self.configure()

        @self.app.get("/ordinary")
        async def ordinary(user: AuthenticatedPrincipal = Depends(get_authenticated_principal)):
            self.accepted.append(user)
            return {"ok": True}

        @self.app.get("/sensitive")
        async def sensitive(user: AuthenticatedPrincipal = Depends(require_current_session)):
            self.accepted.append(user)
            return {"ok": True}

        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="https://local.invalid"
        )
        self.addAsyncCleanup(self.client.aclose)

    def configure(self, publishable=PUBLISHABLE, ttl=60):
        settings = AuthSettings(
            _env_file=None, supabase_project_url=ORIGIN, supabase_publishable_key=publishable,
            auth_jwks_cache_seconds=ttl, auth_http_timeout=1,
        )
        self.app.state.supabase_auth = SupabaseAuth(
            settings, transport=httpx.MockTransport(self.respond)
        )

    async def respond(self, request):
        self.calls.append(str(request.url))
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.extensions["timeout"]["read"], 1)
        await asyncio.sleep(0)
        if str(request.url) == JWKS:
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("apikey", request.headers)
            response = self.jwks
        else:
            self.assertEqual(str(request.url), ISSUER + "/user")
            self.assertTrue(request.headers["apikey"] == PUBLISHABLE)
            self.assertTrue(request.headers["authorization"] == "Bearer " + self.expected_token)
            response = self.user
        if isinstance(response, Exception):
            raise response
        return response

    def token(self, *, key=None, headers=None, omit=(), **claims):
        data = self.claims | claims
        for name in omit:
            del data[name]
        # Sign raw JSON so even malformed claim types reach the verifier.
        return jwt.api_jws.encode(
            json.dumps(data).encode(), key or self.private, algorithm="ES256",
            headers={"kid": "primary"} if headers is None else headers,
        )

    async def check(self, token, status=401, path="/ordinary"):
        self.expected_token = token
        response = await self.client.get(path, headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(response.status_code, status)
        if status == 401:
            self.assertEqual(response.headers["www-authenticate"], "Bearer")
            self.assertEqual(response.json(), {"detail": "Invalid or missing access token"})
        elif status == 503:
            self.assertNotIn("www-authenticate", response.headers)
            self.assertEqual(response.json(), {"detail": "Authentication unavailable"})

    async def test_membership_expiry_and_stale_session_after_body(self):
        from app.api.exceptions import register_exception_handlers
        from app.api.routes import router
        from app.services.security_audit import AuditEvent

        register_exception_handlers(self.app)
        self.app.include_router(router)
        self.expected_token = self.token()
        headers = {"Authorization": "Bearer " + self.expected_token,
                   "X-Organization-ID": str(uuid4()), "Content-Type": "application/json"}
        for stale in (False, True):
            with patch("app.auth.tokens.time", return_value=self.now) as clock, \
                    patch("app.auth.tokens.monotonic", return_value=1) as elapsed, \
                    patch("app.api.memberships.change_member") as change, \
                    patch("app.api.exceptions.security_audit.record") as audit:
                async def stream():
                    if stale:
                        elapsed.return_value = 7
                    else:
                        clock.return_value = self.claims["exp"]
                    yield b'{"role":"employee"}'

                response = await self.client.patch("/api/memberships/" + str(uuid4()),
                                                   headers=headers, content=stream())
                self.assertEqual(response.status_code, 401)
                change.assert_not_called()
                audit.assert_called_once_with(AuditEvent.SESSION_DENIED)

    async def test_ingestion_denied_before_body_or_database(self):
        from app.api.routes import router

        self.app.include_router(router)
        self.expected_token = self.token()
        headers = {"Authorization": "Bearer " + self.expected_token,
                   "X-Organization-ID": str(uuid4()), "Content-Type": "multipart/form-data"}

        async def unread():
            raise AssertionError("upload consumed")
            yield b""

        with patch("app.api.authorization.authorization.current_membership") as lookup:
            for status, expected in ((403, 401), (500, 503)):
                self.user = httpx.Response(status, json={"error_code": "session_not_found"})
                response = await self.client.post("/api/ingest", headers=headers, content=unread())
                self.assertEqual(response.status_code, expected)
            lookup.assert_not_called()

    async def test_rate_limit_rejects_before_provider_then_recovers(self):
        from app.api.deps import RequestBudget

        self.app.state.auth_budget = budget = RequestBudget()
        with patch("app.api.deps.monotonic", return_value=1) as clock:
            for _ in range(120):
                self.assertTrue(budget.admit("127.0.0.1"))
            response = await self.client.get("/sensitive")
            self.assertEqual(response.status_code, 429)
            self.assertFalse(self.calls)
            clock.return_value = 62
            self.assertEqual((await self.client.get("/sensitive")).status_code, 401)

    async def test_saturated_provider_fails_closed(self):
        slots = self.app.state.supabase_auth._slots
        for _ in range(8):
            await slots.acquire()
        await self.check(self.token(), 503, "/sensitive")
        self.assertFalse(self.calls)

    async def test_principal_is_minimal_immutable_and_ignores_metadata(self):
        await self.check(self.token(nbf=self.now - 2, aal="aal2"), 200)
        user, = self.accepted
        self.assertEqual(user.user_id, UUID(self.claims["sub"]))
        self.assertEqual([f.name for f in fields(user)], ["user_id"])
        self.assertNotIn(str(user.user_id), repr(user))
        with self.assertRaises(FrozenInstanceError):
            user.user_id = uuid4()
        self.assertEqual(self.calls, [JWKS])

    async def test_missing_malformed_duplicate_or_non_bearer(self):
        valid = "Bearer " + self.token()
        for headers in ([], [("authorization", "Basic invalid")], [("authorization", "Bearer")],
                        [("authorization", valid), ("authorization", valid)],
                        [("x-admin-key", "fake"), ("cookie", "access_token=fake")]):
            response = await self.client.get("/ordinary", headers=headers)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(response.headers["www-authenticate"], "Bearer")
        unsigned = self.token().rsplit(".", 1)[0] + "."
        for token in ("opaque", "a.b.c", "x" * 16385, self.token() + " junk", unsigned):
            await self.check(token)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.accepted, [])

    async def test_required_claims(self):
        for name in ("sub", "iss", "aud", "exp", "iat", "role", "session_id", "is_anonymous", "aal"):
            with self.subTest(name=name):
                await self.check(self.token(omit=[name]))

    async def test_issuer_audience_and_identity_contract(self):
        for name, values in {
            "iss": [ISSUER + "/", "https://foreign.invalid/auth/v1", [ISSUER]],
            "aud": ["anon", ["authenticated", "other"], "other"],
            "sub": ["broken", str(UUID(int=0)), "0" * 32, 123, None],
            "session_id": ["", "invalid", None, False],
            "role": ["service_role", "anon", "org_admin", None],
            "aal": ["", "aal0", []], "is_anonymous": [True, 0, "false", None],
            "token_type": ["refresh", "id_token"], "token_use": ["id"],
            "type": ["recovery"], "ref": ["project"], "client_id": [str(uuid4())],
        }.items():
            for value in values:
                with self.subTest(name=name, value=value):
                    await self.check(self.token(**{name: value}))
        self.assertEqual(self.accepted, [])

    async def test_expiration_not_before_and_issued_at(self):
        for claims in ({"exp": self.now}, {"exp": self.now - 60}, {"nbf": self.now + 90},
                       {"iat": self.now + 60}, {"iat": str(self.now)}, {"iat": False},
                       {"exp": float(self.now + 60)}, {"nbf": None}, {"iat": -1}):
            await self.check(self.token(**claims))

    async def test_forged_signatures_do_not_trigger_refresh(self):
        other = ec.generate_private_key(ec.SECP256R1())
        for _ in range(3):
            await self.check(self.token(key=other))
        self.assertEqual(self.calls, [JWKS])

    async def test_untrusted_header_and_algorithm_rejected_before_network(self):
        for extra in ({"jku": "https://foreign.invalid"}, {"jwk": self.key},
                      {"x5u": "https://foreign.invalid"}, {"typ": "refresh"}, {"kid": " "},
                      {"kid": "a" * 129}):
            await self.check(self.token(headers={"kid": "primary"} | extra))
        await self.check(self.token(headers={}))
        for algorithm, key in (("none", None), ("HS256", b"x" * 32)):
            await self.check(jwt.encode(self.claims, key, algorithm=algorithm, headers={"kid": "primary"}))
        self.assertEqual(self.calls, [])

    async def test_concurrent_cold_start_and_distinct_unknown_ids_coalesce(self):
        token = self.token()
        await asyncio.gather(*(self.check(token, 200) for _ in range(12)))
        self.assertEqual(self.calls, [JWKS])
        await asyncio.gather(*(self.check(self.token(headers={"kid": str(i)})) for i in range(20)))
        self.assertEqual(self.calls, [JWKS, JWKS])
        self.clock += 30
        await self.check(self.token(headers={"kid": "unknown"}))
        self.assertEqual(len(self.calls), 3)

    async def test_rotation_replaces_old_key_set(self):
        old = self.token()
        await self.check(old, 200)
        rotated = ec.generate_private_key(ec.SECP256R1())
        self.jwks = httpx.Response(200, json={"keys": [public_key(rotated, "next")]})
        await self.check(self.token(key=rotated, headers={"kid": "next"}), 200)
        await self.check(old)
        self.assertEqual(self.calls, [JWKS, JWKS])

    async def test_failed_refresh_keeps_only_unexpired_known_keys(self):
        token = self.token()
        await self.check(token, 200)
        self.jwks = httpx.ReadTimeout("private timeout detail")
        await self.check(self.token(headers={"kid": "other"}), 503)
        await self.check(token, 200)
        await self.check(self.token(headers={"kid": "new"}), 503)
        self.assertEqual(len(self.calls), 2)
        self.clock += 60
        await self.check(token, 503)
        self.assertEqual(len(self.calls), 3)

    async def test_ttl_is_capped_and_refetches(self):
        self.configure(ttl=86400)
        token = self.token()
        await self.check(token, 200)
        self.clock += 599
        await self.check(token, 200)
        self.assertEqual(len(self.calls), 1)
        self.clock += 1
        await self.check(token, 200)
        self.assertEqual(len(self.calls), 2)

    async def test_timeout_cooldown_and_recovery(self):
        valid = self.jwks
        self.jwks = httpx.ConnectTimeout("sensitive context")
        await asyncio.gather(*(self.check(self.token(), 503) for _ in range(10)))
        self.assertEqual(len(self.calls), 1)
        self.clock += 30
        self.jwks = valid
        await self.check(self.token(), 200)

    async def test_whole_request_deadline_cancels_stalled_transport(self):
        async def stalled(request):
            await asyncio.Event().wait()

        self.app.state.supabase_auth = SupabaseAuth(
            self.app.state.supabase_auth.settings, transport=httpx.MockTransport(stalled)
        )
        await asyncio.wait_for(self.check(self.token(), 503), timeout=3)

    async def test_lazy_client_uses_one_cache_across_requests(self):
        settings = self.app.state.supabase_auth.settings
        del self.app.state.supabase_auth
        with patch("app.api.deps.get_auth_settings", return_value=settings), patch(
            "app.api.deps.SupabaseAuth",
            side_effect=lambda cfg: SupabaseAuth(cfg, transport=httpx.MockTransport(self.respond)),
        ) as factory:
            await self.check(self.token(), 200)
            await self.check(self.token(), 200)
        factory.assert_called_once_with(settings)
        self.assertEqual(self.calls, [JWKS])

    async def test_invalid_or_oversized_jwks_and_redirects(self):
        for response in (
            httpx.Response(302, headers={"location": "https://foreign.invalid"}),
            httpx.Response(500), httpx.Response(200, content=b"not json"),
            httpx.Response(200, content=b" " * MAX_RESPONSE_BYTES + self.jwks.content),
            httpx.Response(200, json={"keys": [dict(self.key, kid=str(i)) for i in range(MAX_KEYS + 1)]}),
            httpx.Response(200, json={"keys": [self.key, self.key]}),
            httpx.Response(200, json={"keys": []}),
        ):
            self.configure()
            self.jwks = response
            await self.check(self.token(), 503)
        self.assertEqual(set(self.calls), {JWKS})

    async def test_mismatched_private_or_malformed_keys(self):
        for changes in ({"alg": "HS256"}, {"crv": "P-384"}, {"kty": "RSA"}, {"use": "enc"},
                        {"key_ops": ["sign"]}, {"x": None}, {"y": "a" * 43}, {"d": "private"}):
            self.configure()
            self.jwks = httpx.Response(200, json={"keys": [self.key | changes]})
            await self.check(self.token(), 503)

    async def test_missing_or_invalid_configuration_fails_closed(self):
        del self.app.state.supabase_auth
        with patch("app.api.deps.get_auth_settings", return_value=AuthSettings(_env_file=None)):
            await self.check(self.token(), 503)
        with patch("app.api.deps.get_auth_settings", side_effect=lambda: AuthSettings(
            _env_file=None, supabase_project_url="http://invalid.invalid"
        )):
            await self.check(self.token(), 503)
        self.assertEqual(self.calls, [])

    async def test_sensitive_session_is_bound_to_token_and_never_cached(self):
        token = self.token()
        await self.check(token, 200, "/sensitive")
        self.user = httpx.Response(403, json={"error_code": "session_not_found"})
        await self.check(token, 401, "/sensitive")
        self.assertEqual(self.calls, [JWKS, ISSUER + "/user", ISSUER + "/user"])
        self.assertEqual(len(self.accepted), 1)

    async def test_session_check_denies_invalid_token_anonymous_and_subject_mismatch(self):
        await self.check(self.token(is_anonymous=True), 401, "/sensitive")
        self.assertEqual(self.calls, [JWKS])
        for user in ({"id": str(uuid4()), "is_anonymous": False},
                     {"id": self.claims["sub"], "is_anonymous": True}):
            self.user = httpx.Response(200, json=user)
            await self.check(self.token(), 401, "/sensitive")

    async def test_expiration_during_online_check_denies_sensitive_action(self):
        with patch("app.auth.tokens.time", return_value=self.claims["exp"]):
            await self.check(self.token(), 401, "/sensitive")
        self.assertEqual(self.calls, [JWKS, ISSUER + "/user"])
        self.assertEqual(self.accepted, [])

    async def test_no_sensitive_fallback_on_session_outage_or_bad_key(self):
        for response in (httpx.ConnectTimeout("private"), httpx.Response(429),
                         httpx.Response(401, json={"message": "bad project key"}),
                         httpx.Response(302, headers={"location": "https://foreign.invalid"}),
                         httpx.Response(200, json={})):
            self.user = response
            await self.check(self.token(), 503, "/sensitive")
        self.calls.clear()
        for key in (None, "sb_secret_fake", "invalid"):
            self.configure(publishable=key)
            await self.check(self.token(), 503, "/sensitive")
        self.assertEqual(self.calls, [JWKS] * 3)
        self.assertEqual(self.accepted, [])

    async def test_no_credentials_or_claims_in_logs_and_errors(self):
        token = self.token()
        self.user = httpx.ReadTimeout("provider-private")
        with self.assertLogs(level="INFO") as logs:
            await self.check(token, 503, "/sensitive")
            await self.check(self.token(role="anon"))
        for value in (token, PUBLISHABLE, self.claims["sub"], self.claims["email"],
                      self.claims["session_id"], "provider-private"):
            self.assertFalse(value in str(logs.output))
