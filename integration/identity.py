"""Signed requests through FastAPI, the real verifier and the guarded runtime pool."""

from contextlib import ExitStack
from time import time
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm

from app.auth.supabase import SupabaseAuth
from app.core.config import AuthSettings, Settings
from .actors import AccessCase
from .local import RUNTIME, connect, require

PROJECT = "https://lab.invalid"
ISSUER = PROJECT + "/auth/v1"
PROFILE = "/api/profiles/me"
MEMBERSHIP = "/api/memberships/me"
INVALID = "Invalid or missing access token"


class SignedRequests(AccessCase):
    def setUp(self) -> None:
        require(all(config.model_config["env_file"] is None for config in (Settings, AuthSettings)),
                "Run through python -m integration")
        from app.main import app

        super().setUp()
        self.use_lab(RUNTIME)
        self.rotate("first")
        self.jwks_calls = self.session_calls = 0
        self.available = True
        self.revoked = False
        settings = AuthSettings(_env_file=None, supabase_project_url=PROJECT,
                                supabase_publishable_key="sb_publishable_lab")
        auth = SupabaseAuth(settings, transport=httpx.MockTransport(self.provider))
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(app.state, "supabase_auth", auth, create=True))
        self.client = stack.enter_context(TestClient(app))

    def rotate(self, kid: str) -> None:
        self.kid = kid
        self.key = ec.generate_private_key(ec.SECP256R1())

    def provider(self, request: httpx.Request) -> httpx.Response:
        self.assertEqual(request.method, "GET")
        if str(request.url) == ISSUER + "/.well-known/jwks.json":
            self.jwks_calls += 1
            self.assertFalse("authorization" in request.headers or "apikey" in request.headers)
            if not self.available:
                raise httpx.ReadTimeout("Synthetic outage")
            public = ECAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
            return httpx.Response(200, json={"keys": [dict(public, kid=self.kid, alg="ES256")]})
        self.assertEqual(str(request.url), ISSUER + "/user")
        self.session_calls += 1
        self.assertTrue(request.headers.get("authorization") == self.expected_bearer)
        if self.revoked:
            return httpx.Response(403, json={"error_code": "session_not_found"})
        return httpx.Response(200, json={"id": self.expected_subject, "is_anonymous": False})

    def headers(self, profile: UUID, org: UUID | None = None, **changes: object) -> dict[str, str]:
        now = int(time())
        claims = {
            "iss": ISSUER, "sub": str(profile), "aud": "authenticated", "role": "authenticated",
            "session_id": str(uuid4()), "is_anonymous": False, "aal": "aal1",
            "iat": now - 120, "exp": now + 300,
            "user_metadata": {"role": "org_admin", "organization_id": str(self.a.org)},
            **changes,
        }
        token = jwt.encode(claims, self.key, algorithm="ES256", headers={"kid": self.kid})
        self.expected_bearer = "Bearer " + token
        self.expected_subject = str(profile)
        result = {"Authorization": self.expected_bearer}
        if org:
            result["X-Organization-ID"] = str(org)
        return result

    def rejection(self, result: httpx.Response, status: int, detail: str) -> None:
        self.assertEqual(result.status_code, status)
        self.assertTrue(result.json() == {"detail": detail}, "Unexpected public error detail")
        if status == 401:
            self.assertEqual(result.headers.get("www-authenticate"), "Bearer")

    def assert_unregistered(self) -> None:
        with connect() as db:
            self.assertEqual(db.execute("SELECT id FROM profiles WHERE id=%s",
                                        (self.newcomer,)).fetchall(), [])

    def test_credential_rejections_before_provisioning(self) -> None:
        self.rejection(self.client.post(PROFILE), 401, INVALID)
        for changes in ({"exp": int(time()) - 60}, {"aud": "other"}, {"role": "service_role"},
                        {"is_anonymous": True}, {"sub": "invalid"}, {"session_id": ""},
                        {"iss": "https://another.invalid/auth/v1"}):
            with self.subTest(claim=next(iter(changes))):
                headers = self.headers(self.newcomer, **changes)
                self.rejection(self.client.post(PROFILE, headers=headers), 401, INVALID)
        self.assert_unregistered()
        self.assertEqual(self.client.post(PROFILE, headers=self.headers(self.newcomer)).status_code, 200)

    def test_jwks_outage_does_not_provision(self) -> None:
        self.available = False
        for _ in range(2):
            response = self.client.post(PROFILE, headers=self.headers(self.newcomer))
            self.rejection(response, 503, "Authentication unavailable")
        self.assertEqual(self.jwks_calls, 1)
        self.assert_unregistered()

    def test_rotation_replaces_key_set_and_rejects_retired_token(self) -> None:
        old = self.headers(self.a.profile, self.a.org)
        self.assertEqual(self.client.get(MEMBERSHIP, headers=old).status_code, 200)
        self.rotate("next")
        new = self.headers(self.a.profile, self.a.org)
        current = self.client.get(MEMBERSHIP, headers=new)
        self.assertEqual(current.status_code, 200)
        self.assertEqual(current.json()["membership_id"], str(self.a.member))
        self.rejection(self.client.get(MEMBERSHIP, headers=old), 401, INVALID)
        self.assertEqual(self.jwks_calls, 2)

    def test_first_login_idempotent_and_cannot_assign_authority(self) -> None:
        self.assert_unregistered()
        headers = self.headers(self.newcomer, self.a.org)
        forged = {"role": "org_admin", "organization_id": str(self.a.org)}
        self.rejection(self.client.post(PROFILE, headers=headers, json=forged),
                       422, "Request body not allowed")
        self.assert_unregistered()
        first = self.client.post(PROFILE, headers=headers)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["id"], str(self.newcomer))
        again = self.client.post(PROFILE, headers=self.headers(self.newcomer))
        self.assertEqual(again.status_code, 200)
        self.assertEqual(first.json(), again.json())
        self.rejection(self.client.get(MEMBERSHIP, headers=headers), 403, "Access denied.")
        with connect() as db:
            self.assertEqual(db.execute("""
                SELECT p.id, p.active, m.id FROM profiles p
                LEFT JOIN memberships m ON m.profile_id=p.id WHERE p.id=%s
            """, (self.newcomer,)).fetchall(), [(self.newcomer, True, None)])

    def test_blocked_profiles_memberships_and_nonmembers(self) -> None:
        headers = self.headers(self.inactive_profile.profile)
        for method in ("GET", "POST"):
            self.rejection(self.client.request(method, PROFILE, headers=headers), 403, "Profile inactive.")
        for subject in (self.inactive_profile.profile, self.inactive_member.profile,
                        self.outsider, self.admin_b.profile):
            response = self.client.get(MEMBERSHIP, headers=self.headers(subject, self.a.org))
            self.rejection(response, 403, "Access denied.")
        self.assertEqual(self.client.get(PROFILE, headers=self.headers(self.outsider)).status_code, 200)

    def test_dual_role_and_upload_authorization(self) -> None:
        for actor, tenant, role in ((self.a, self.a, "employee"), (self.dual_a, self.a, "kb_admin"),
                                    (self.dual_b, self.b, "employee"), (self.admin_b, self.b, "org_admin")):
            with self.subTest(tenant=tenant.org, role=role):
                headers = self.headers(actor.profile, tenant.org)
                me = self.client.get(MEMBERSHIP, headers=headers)
                self.assertEqual(me.status_code, 200)
                self.assertEqual(me.json(), {
                    "role": role, "organization_id": str(tenant.org),
                    "membership_id": str(actor.member), "profile_id": str(actor.profile),
                })
                result = self.client.post("/api/ingest", headers=headers,
                                          files={"file": ("lab.txt", b"synthetic")})
                if role == "employee":
                    self.rejection(result, 403, "Access denied.")
                else:
                    self.rejection(result, 503, "Secure document ingestion is not yet available.")

    def test_sensitive_role_change_requires_current_session_and_local_admin(self) -> None:
        def promote(subject: UUID, member: UUID) -> httpx.Response:
            return self.client.patch(f"/api/memberships/{member}",
                                     headers=self.headers(subject, self.a.org), json={"role": "kb_admin"})

        self.rejection(promote(self.kb.profile, self.a.member), 403, "Access denied.")
        self.rejection(promote(self.admin_a.profile, self.b.member), 404, "Resource not found.")
        self.revoked = True
        self.rejection(promote(self.admin_a.profile, self.a.member), 401, INVALID)
        self.revoked = False
        me = self.client.get(MEMBERSHIP, headers=self.headers(self.a.profile, self.a.org))
        self.assertEqual(me.json()["role"], "employee")
        result = promote(self.admin_a.profile, self.a.member)
        self.assertEqual(result.status_code, 204)
        self.assertEqual(self.session_calls, 4)
        me = self.client.get(MEMBERSHIP, headers=self.headers(self.a.profile, self.a.org))
        self.assertEqual(me.json()["role"], "kb_admin")
        with connect() as db:
            self.assertEqual(db.execute("""
                SELECT organization_id, actor_id, request_id, event FROM audit_logs
                WHERE outcome='success' AND organization_id=ANY(%s)
            """, ([self.a.org, self.b.org],)).fetchall(), [
                (self.a.org, self.admin_a.member, UUID(result.headers["x-request-id"]),
                 "membership.role_changed")
            ])
