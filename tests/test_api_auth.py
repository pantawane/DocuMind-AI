"""API-level regression tests for authentication, authorization,
invalid input and tenant resource isolation.

No real credentials and no external calls: authentication and membership
resolution are overridden with fakes so every test runs fully offline.
"""

import json
import os
import unittest
from contextlib import ExitStack
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from pydantic import ValidationError
from fastapi.testclient import TestClient

from app.api.deps import get_authenticated_principal, require_current_session
from app.auth.permissions import OrganizationContext, Role
from app.auth.tokens import AuthenticatedPrincipal
from app.core.config import Settings
from app.core.exceptions import DocuMindError

PRINCIPAL = AuthenticatedPrincipal(user_id=uuid4())
ORGANIZATION_ID = uuid4()
QUESTION = "RAW SECRET QUESTION THAT MUST NOT BE LOGGED"


def _membership_context(role: Role) -> OrganizationContext:
    return OrganizationContext(
        profile_id=uuid4(),
        organization_id=ORGANIZATION_ID,
        membership_id=uuid4(),
        role=role,
    )


class AppWithAuth:
    """Test harness: real app with auth/membership dependencies overridden."""

    def __init__(self, principal=PRINCIPAL, membership=None):
        from app.main import app

        self.app = app
        self.app.dependency_overrides.clear()
        if principal is not None:
            self.app.dependency_overrides[get_authenticated_principal] = lambda: principal
            self.app.dependency_overrides[require_current_session] = lambda: principal
        if membership is not None:
            self.patch = patch(
                "app.api.authorization.authorization.current_membership",
                return_value=membership,
            )
            self.patch.start()
        else:
            self.patch = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.patch is not None:
            self.patch.stop()
        self.app.dependency_overrides.clear()

    @property
    def client(self):
        return TestClient(self.app)


class PublicRoutesTests(unittest.TestCase):
    """Requirement: health stays public and never challenges authentication."""

    def test_health_is_public_without_credentials(self):
        with AppWithAuth(principal=None) as harness:
            response = harness.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")


class ChatAuthorizationTests(unittest.TestCase):
    """Requirement: /api/chat needs an active membership, then fails closed."""

    def _post_chat(self, harness, payload=None, headers=None):
        return harness.client.post(
            "/api/chat",
            content=json.dumps(payload) if payload is not None else None,
            headers=headers or {},
        )

    def test_chat_rejects_anonymous_requests(self):
        with AppWithAuth(principal=None) as harness:
            response = self._post_chat(harness, {"question": QUESTION})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {"detail": "Invalid or missing access token"})

    def test_chat_rejects_missing_organization_selector(self):
        with AppWithAuth() as harness:
            response = self._post_chat(harness, {"question": QUESTION})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"detail": "Expected one valid X-Organization-ID"})

    def test_chat_rejects_malformed_organization_selector(self):
        with AppWithAuth() as harness:
            response = self._post_chat(
                harness, {"question": QUESTION},
                headers={"x-organization-id": "not-a-uuid"},
            )
        self.assertEqual(response.status_code, 400)

    def test_chat_denied_without_active_membership(self):
        def denied(principal, organization_id):
            from app.auth.permissions import denied
            raise denied()

        with patch("app.api.authorization.authorization.current_membership", side_effect=denied), \
                AppWithAuth() as harness:
            response = self._post_chat(
                harness, {"question": QUESTION},
                headers={"x-organization-id": str(ORGANIZATION_ID)},
            )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "Access denied."})

    def test_chat_fails_closed_for_active_member(self):
        with AppWithAuth(membership=_membership_context(Role.EMPLOYEE)) as harness:
            response = self._post_chat(
                harness, {"question": QUESTION},
                headers={"x-organization-id": str(ORGANIZATION_ID)},
            )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Permission-aware retrieval is not yet available."})

    def test_chat_log_excludes_the_raw_question(self):
        with AppWithAuth(membership=_membership_context(Role.EMPLOYEE)) as harness:
            with self.assertLogs("app.api.routes", level="ERROR") as logs:
                response = self._post_chat(
                    harness, {"question": QUESTION},
                    headers={"x-organization-id": str(ORGANIZATION_ID)},
                )
        self.assertEqual(response.status_code, 503)
        output = "\n".join(logs.output)
        self.assertNotIn(QUESTION, output)
        self.assertIn("retrieval.not_available", output)


class IngestAuthorizationTests(unittest.TestCase):
    """Requirement: /api/ingest needs KB or org admin, then fails closed."""

    def _post_ingest(self, harness, headers=None, files=None):
        return harness.client.post("/api/ingest", headers=headers or {}, files=files)

    def test_ingest_rejects_anonymous_requests(self):
        with AppWithAuth(principal=None) as harness:
            response = self._post_ingest(harness, files={"file": ("x.txt", b"hello", "text/plain")})
        self.assertEqual(response.status_code, 401)

    @patch("app.services.security_audit.tenant_transaction")
    def test_ingest_rejects_non_admin_membership(self, transaction):
        session = transaction.return_value.__enter__.return_value
        session.scalar.return_value = True
        for role in (Role.EMPLOYEE,):
            with AppWithAuth(membership=_membership_context(role)) as harness:
                response = self._post_ingest(
                    harness,
                    headers={"x-organization-id": str(ORGANIZATION_ID)},
                    files={"file": ("x.txt", b"hello", "text/plain")},
                )
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.json(), {"detail": "Access denied."})
            session.scalar.assert_called_once()
            params = session.scalar.call_args.args[1]
            self.assertEqual(params["request"].hex, response.headers["x-request-id"])

    def test_ingest_fails_closed_for_admin_roles(self):
        for role in (Role.KB_ADMIN, Role.ORG_ADMIN):
            with AppWithAuth(membership=_membership_context(role)) as harness:
                response = self._post_ingest(
                    harness,
                    headers={"x-organization-id": str(ORGANIZATION_ID)},
                    files={"file": ("x.txt", b"hello", "text/plain")},
                )
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json(), {"detail": "Secure document ingestion is not yet available."})

    def test_ingest_rejects_invalid_upload_input_even_for_admin(self):
        with AppWithAuth(membership=_membership_context(Role.KB_ADMIN)) as harness:
            response = self._post_ingest(
                harness,
                headers={"x-organization-id": str(ORGANIZATION_ID)},
            )
        self.assertEqual(response.status_code, 422)


class InvalidInputTests(unittest.TestCase):
    """Validate chat bodies only after checking access."""

    def test_anonymous_malformed_json_requires_auth_first(self):
        with AppWithAuth(principal=None) as harness:
            result = harness.client.post("/api/chat", content=b"{", headers={"content-type": "application/json"})
        self.assertEqual(result.status_code, 401)

    def test_one_character_question_is_rejected_after_authorization(self):
        with AppWithAuth(membership=_membership_context(Role.EMPLOYEE)) as harness:
            response = harness.client.post(
                "/api/chat", json={"question": "x"},
                headers={"X-Organization-ID": str(ORGANIZATION_ID)},
            )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json(), {"detail": "Invalid chat request"})

    def test_chat_rejected_input_is_bounded_and_redacted(self):
        with AppWithAuth(membership=_membership_context(Role.EMPLOYEE)) as harness:
            for size, status in [(3100, 422), (42000, 413)]:
                result = harness.client.post("/api/chat", json={"question": QUESTION + "x" * size},
                                             headers={"x-organization-id": str(ORGANIZATION_ID)})
                self.assertEqual(result.status_code, status)
                self.assertNotIn(QUESTION, result.text)

    def test_chat_rejects_missing_question(self):
        with AppWithAuth(membership=_membership_context(Role.EMPLOYEE)) as harness:
            response = harness.client.post(
                "/api/chat",
                content=json.dumps({}),
                headers={"x-organization-id": str(ORGANIZATION_ID)},
            )
        self.assertEqual(response.status_code, 422)

    def test_chat_rejects_non_json_body(self):
        with AppWithAuth(membership=_membership_context(Role.EMPLOYEE)) as harness:
            response = harness.client.post(
                "/api/chat",
                content=b"{not json",
                headers={"x-organization-id": str(ORGANIZATION_ID),
                         "content-type": "application/json"},
            )
        self.assertEqual(response.status_code, 422)

class ResourceIsolationTests(unittest.TestCase):
    """Requirement: missing and inaccessible resources are indistinguishable."""

    def test_profile_missing_returns_indistinguishable_404(self):
        def get_profile(principal):
            return None

        with patch("app.services.profiles.get_profile", side_effect=get_profile), \
                AppWithAuth() as harness:
            response = harness.client.get(
                "/api/profiles/me",
                headers={"x-organization-id": str(ORGANIZATION_ID)},
            )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Profile not found"})

    def test_memberships_require_a_verified_session(self):
        with AppWithAuth(principal=None) as harness:
            response = harness.client.get(
                "/api/memberships/me",
                headers={"x-organization-id": str(ORGANIZATION_ID)},
            )
        self.assertEqual(response.status_code, 401)

    def test_memberships_denied_for_inaccessible_tenant(self):
        def denied(principal, organization_id):
            from app.auth.permissions import denied
            raise denied()

        with patch("app.api.authorization.authorization.current_membership", side_effect=denied), \
                AppWithAuth() as harness:
            response = harness.client.get(
                "/api/memberships/me",
                headers={"x-organization-id": str(ORGANIZATION_ID)},
            )
        self.assertEqual(response.status_code, 403)


class PilotIsolationTests(unittest.TestCase):
    def test_startup_and_disabled_routes_never_use_pilot_services(self):
        targets = (
            "sqlite3.connect", "app.services.audit.write_audit",
            "app.rag.workflow.ask", "app.providers.llm.get_llm",
            "app.providers.web_search.run_tavily_search", "app.providers.embeddings.get_embeddings",
            "app.providers.vectorstore.get_retriever", "app.providers.vectorstore.add_documents",
            "app.services.ingestion.load_file", "pathlib.Path.write_bytes",
            "starlette.formparsers.SpooledTemporaryFile",
        )
        with ExitStack() as stack:
            guards = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in targets]
            with AppWithAuth(membership=_membership_context(Role.KB_ADMIN)) as harness, harness.client as client:
                headers = {"x-organization-id": str(ORGANIZATION_ID)}
                self.assertEqual(client.post("/api/chat", json={"question": QUESTION}, headers=headers).status_code, 503)
                self.assertEqual(client.post("/api/ingest", files={"file": ("x.txt", b"hello")}, headers=headers).status_code, 503)
            for guard in guards:
                guard.assert_not_called()

    def test_upload_authorization_precedes_multipart_parsing(self):
        with patch("starlette.requests.Request.form") as parse:
            with AppWithAuth(principal=None) as harness:
                result = harness.client.post("/api/ingest", headers={"X-Admin-Key": "pilot"},
                                             files={"file": ("x.txt", b"hello")})
                self.assertEqual(result.status_code, 401)
            with AppWithAuth() as harness:
                for headers in ({}, {"x-organization-id": "invalid"}):
                    result = harness.client.post("/api/ingest", headers=headers, files={"file": ("x.txt", b"hi")})
                    self.assertEqual(result.status_code, 400)
            parse.assert_not_called()


class CorsTests(unittest.TestCase):
    """Requirement: CORS allows explicitly configured origins only, never a wildcard."""

    def test_cors_defaults_to_no_configured_origins(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(Settings(_env_file=None).cors_origins, [])

    def test_cors_rejects_non_origins(self):
        for origin in ("*", "null", "https://*.example.com", "https://user@example.com", "https://example.com/path"):
            with self.subTest(origin=origin), self.assertRaises(ValidationError):
                Settings(_env_file=None, cors_origins=["https://app.example.com", origin])

    def test_cors_accepts_configured_origins(self):
        settings = Settings(cors_origins=["https://app.example.com", "http://localhost:8080"])
        self.assertEqual(settings.cors_origins, ["https://app.example.com", "http://localhost:8080"])

    def test_cors_allows_configured_origin_and_refuses_others(self):
        from app.main import configure_cors
        app_ = FastAPI()
        configure_cors(app_, ["https://app.example.com"])

        @app_.get("/api/health")
        def health():
            return {"status": "ok"}

        client = TestClient(app_)
        allowed_preflight = client.options("/api/chat", headers={
            "origin": "https://app.example.com", "access-control-request-method": "POST",
            "access-control-request-headers": "authorization,content-type,x-organization-id",
        })
        self.assertEqual(allowed_preflight.status_code, 200)
        self.assertNotIn("access-control-allow-credentials", allowed_preflight.headers)
        allowed = client.get("/api/health", headers={"origin": "https://app.example.com"})
        self.assertEqual(
            allowed.headers.get("access-control-allow-origin"), "https://app.example.com"
        )
        blocked = client.get("/api/health", headers={"origin": "https://evil.example"})
        self.assertNotIn("access-control-allow-origin", blocked.headers)
        preflight = client.options(
            "/api/health",
            headers={"origin": "https://evil.example", "access-control-request-method": "GET"},
        )
        self.assertNotIn("access-control-allow-origin", preflight.headers)


class DocuMindErrorContractTests(unittest.TestCase):
    """Requirement: consistent error contract, internal detail never leaks."""

    def test_documind_error_returns_detail_only(self):
        app_ = FastAPI()
        from app.api.exceptions import register_exception_handlers
        register_exception_handlers(app_)

        @app_.get("/fail")
        def endpoint():
            raise DocuMindError(
                message="tenant operation unavailable",
                error_code="retrieval.not_available",
                status_code=503,
                internal_detail="must not leak: sk-1234567890abcdef",
            )

        client = TestClient(app_, raise_server_exceptions=False)
        response = client.get("/fail")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "tenant operation unavailable"})


if __name__ == "__main__":
    unittest.main()
