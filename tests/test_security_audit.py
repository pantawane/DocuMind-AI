"""Offline security event, identity, rollback and privacy regressions."""

import unittest
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID, uuid4

from app.auth.permissions import OrganizationContext, Role, TenantDenial, hidden
from app.core.exceptions import ConfigurationError
from app.core.logging import redact_secrets
from app.db.postgres import DatabaseError
from app.observability.tracing import request_context
from app.services.security_audit import AuditEvent, SecurityAuditService

DENIED = AuditEvent.AUTHORIZATION_DENIED
LOG = "app.services.security_audit"


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.actor = OrganizationContext(uuid4(), uuid4(), uuid4(), Role.EMPLOYEE)
        self.service = SecurityAuditService()
        patcher = patch(LOG + ".tenant_transaction")
        self.transaction = patcher.start()
        self.addCleanup(patcher.stop)
        self.scope = self.transaction.return_value
        self.session = self.scope.__enter__.return_value
        self.session.scalar.return_value = True

    def write(self):
        self.service.record(DENIED, self.actor)
        self.session.scalar.assert_called_once()
        return self.session.scalar.call_args.args[1]

    def test_fixed_command(self):
        params = self.write()
        self.assertEqual(set(params), {"member", "request", "elapsed"})
        self.assertEqual(str(self.session.scalar.call_args.args[0]),
                         "SELECT documind.record_denial(:member, :request, :elapsed)")
        self.session.add.assert_not_called()

    def test_bound_identity(self):
        self.assertEqual(self.write()["member"], self.actor.membership_id)
        principal, org = self.transaction.call_args.args
        self.assertEqual((principal.user_id, org), (self.actor.profile_id, self.actor.organization_id))

    def test_commit(self):
        self.write()
        self.scope.__exit__.assert_called_once_with(None, None, None)

    def test_request_id(self):
        request = uuid4()
        with request_context(request.hex):
            self.assertEqual(self.write()["request"], request)

    def test_missing_request_id(self):
        self.assertEqual(self.write()["request"].version, 4)

    def test_nil_request_id(self):
        with request_context(UUID(int=0).hex):
            self.assertTrue(self.write()["request"].int)

    def test_invalid_request_id(self):
        with request_context("Bearer private"):
            self.assertEqual(self.write()["request"].version, 4)

    def test_duration(self):
        with patch(LOG + ".get_request_duration_ms", return_value=41.9):
            self.assertEqual(self.write()["elapsed"], 42)

    def test_duration_bounds(self):
        with patch(LOG + ".get_request_duration_ms", return_value=2**32):
            self.assertEqual(self.write()["elapsed"], 2**31 - 1)

    def test_invalid_context(self):
        for name in ("profile_id", "organization_id", "membership_id"):
            for bad in (None, "malformed", UUID(int=0)):
                with self.subTest(name=name, value=bad), self.assertLogs(LOG, "ERROR"):
                    self.service.record(DENIED, replace(self.actor, **{name: bad}))
        self.transaction.assert_not_called()

    def test_unknown_event(self):
        with self.assertRaises(ValueError):
            self.service.record("membership.added", self.actor)
        self.transaction.assert_not_called()

    def test_no_auth_tenant(self):
        with self.assertRaises(ValueError):
            self.service.record(AuditEvent.TOKEN_REJECTED, self.actor)
        self.transaction.assert_not_called()

    def test_no_metadata_input(self):
        for key in ("path", "role", "error_code", "permission", "document_id"):
            with self.assertRaises(TypeError):
                self.service.record(DENIED, self.actor, metadata={key: "Bearer private"})
        self.transaction.assert_not_called()

    def test_no_request_override(self):
        with self.assertRaises(TypeError):
            self.service.record(DENIED, self.actor, request_id=uuid4())

    def test_unknown_tenant(self):
        with self.assertLogs(LOG, "WARNING") as logs:
            self.service.record(DENIED)
        self.assertIn("event=authorization.denied outcome=denied", logs.output[0])
        self.transaction.assert_not_called()

    def test_auth_events(self):
        for event, outcome in ((AuditEvent.TOKEN_REJECTED, "failure"),
                               (AuditEvent.SESSION_DENIED, "denied")):
            with self.assertLogs(LOG, "WARNING") as logs:
                self.service.record(event)
            self.assertIn(f"event={event.value} outcome={outcome}", logs.output[0])
        self.transaction.assert_not_called()

    def test_inactive_context(self):
        self.session.scalar.return_value = False
        with self.assertLogs(LOG, "ERROR") as logs:
            self.write()
        self.assertIn("inactive_context", logs.output[0])

    def test_database_unavailable(self):
        self.transaction.side_effect = DatabaseError()
        with self.assertLogs(LOG, "ERROR") as logs:
            self.service.record(DENIED, self.actor)
        self.assertIn("DatabaseError", logs.output[0])

    def test_missing_config(self):
        self.transaction.side_effect = ConfigurationError("private")
        with self.assertLogs(LOG, "ERROR") as logs:
            self.service.record(DENIED, self.actor)
        self.assertNotIn("private", logs.output[0])

    def test_commit_failure(self):
        self.scope.__exit__.side_effect = RuntimeError("postgresql://secret")
        request = uuid4()
        with request_context(request.hex), self.assertLogs(LOG, "ERROR") as logs:
            self.write()
        self.assertIn(request.hex, logs.output[0])
        self.assertNotIn("secret", logs.output[0])

    def test_failed_write_omits_identity(self):
        self.session.scalar.side_effect = RuntimeError("private")
        with self.assertLogs(LOG, "ERROR") as logs:
            self.service.record(DENIED, self.actor)
        for value in (self.actor.profile_id, self.actor.membership_id, self.actor.organization_id):
            self.assertNotIn(str(value), logs.output[0])

    def test_hidden_resource_stays_hidden(self):
        exc = TenantDenial(self.actor, hidden())
        self.assertEqual((exc.status_code, exc.message), (404, "Resource not found."))
        self.assertNotIn(str(self.actor.membership_id), str(exc))

    def test_redaction(self):
        for prefix in ("sk-", "tvly-", "pckey-", "gsk_"):
            self.assertEqual(redact_secrets(prefix + "private"), "[REDACTED]")

    def test_normal_log_text(self):
        self.assertEqual(redact_secrets("no secret here"), "no secret here")
