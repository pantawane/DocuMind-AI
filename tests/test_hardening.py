"""Offline checks for Phase 4 review fixes."""
import json
import logging
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import URL

from app.auth.permissions import OrganizationContext, Role, TenantDenial
from app.auth.tokens import CurrentSession
from app.core.config import Settings
from app.core.exceptions import AuthenticationError, ConfigurationError
from app.core.logging import StructuredFormatter
from app.db.security import security_digest, verify_project
from app.services.memberships import add_member, change_member


class Hardening(unittest.TestCase):
    def test_credential_redaction(self):
        keys = dict.fromkeys(("groq_api_key", "admin_api_key", "pinecone_api_key", "tavily_api_key"), "marker")
        settings = Settings(_env_file=None, **keys)
        self.assertNotIn("marker", repr(settings) + settings.model_dump_json())
        for value in ("Bearer marker", "postgresql+psycopg://user:marker@localhost/db",
                      "sb_secret_marker", "sb_publishable_marker", "eyJabc.payload.marker"):
            record = logging.LogRecord("test", 20, "", 1, "received %s", (value,), None)
            self.assertNotIn("marker", json.loads(StructuredFormatter().format(record))["message"])

    def test_preview_is_inert(self):
        from app.main import app
        with TestClient(app) as client:
            response = client.get("/")
            self.assertEqual(response.status_code, 200)
            self.assertIn("Chat and uploads are disabled", response.text)
            self.assertNotIn("adminKey", response.text)
            self.assertNotIn("<script", response.text)
            self.assertEqual(client.get("/static/js/app.js").status_code, 404)

    def test_configuration_and_caching(self):
        from app.main import app
        from app.api.deps import get_authenticated_principal

        with patch.dict(app.dependency_overrides, {get_authenticated_principal: lambda: CurrentSession(uuid4(), 1, 1)}), \
                patch("app.api.routes.profile_service.get_profile", side_effect=ConfigurationError("private")), \
                TestClient(app) as client:
            result = client.get("/api/profiles/me")
            self.assertEqual(result.status_code, 503)
            self.assertNotIn("private", result.text)
            self.assertIn("no-store", result.headers["cache-control"])

    def test_unapproved_subject_and_expiry_do_not_reach_sql_command(self):
        actor = OrganizationContext(uuid4(), uuid4(), uuid4(), Role.ORG_ADMIN)
        principal = CurrentSession(actor.profile_id, 1, 1)
        with patch("app.services.memberships.tenant_transaction") as tx, \
                patch("app.services.memberships.membership_context", return_value=actor), \
                patch("app.services.memberships.get_settings", return_value=Settings(_env_file=None)):
            with self.assertRaises(TenantDenial):
                add_member(principal, actor.organization_id, uuid4(), Role.EMPLOYEE)
            with self.assertRaises(AuthenticationError):
                change_member(principal, actor.organization_id, uuid4(), role=None)
            tx.return_value.__enter__.return_value.scalar.assert_not_called()

    def test_policy_drift_changes_digest(self):
        def digest(predicate):
            execute = MagicMock()
            execute.return_value.fetchall.side_effect = [[(predicate,)] * 30, [("helper",)] * 4, [("grant",)]]
            return security_digest(execute)
        self.assertNotEqual(digest("tenant"), digest("false"))

    def test_deployment_pairing(self):
        url = URL.create("postgresql", username="documind_runtime.demo", database="postgres",
                         host="aws-1.pooler.supabase.com")
        verify_project(url, "https://demo.supabase.co", "a" * 64)
        with self.assertRaises(ConfigurationError):
            verify_project(url, "https://other.supabase.co", "a" * 64)
