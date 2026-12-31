"""Membership invariants and locking under the real restricted login."""

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from psycopg.errors import LockNotAvailable
from sqlalchemy import event

from app.auth.permissions import DocumentAction, Role
from app.auth.tokens import AuthenticatedPrincipal, CurrentSession
from unittest.mock import patch
from app.core.exceptions import AuthorizationError, ValidationError
from app.db.postgres import DatabaseError
from app.observability.tracing import request_context
from app.services.authorization import authorize_document, current_membership
from app.services.memberships import add_member, change_member
from .fixtures import insert
from .local import OWNER, RUNTIME, connect, verify
from .profiles import LabCase


class MembershipCase(LabCase):
    def setUp(self):
        with connect() as db, db.transaction():
            self.org = insert(db, "organizations", slug="lab-" + uuid4().hex, name="Synthetic")
            self.a, self.b, self.c = [
                CurrentSession(insert(db, "profiles", id=uuid4()), int(time.time()) + 300, time.monotonic()) for _ in range(3)
            ]
            self.ma, self.mb = [
                insert(db, "memberships", organization_id=self.org, profile_id=p.user_id,
                       role="org_admin") for p in (self.a, self.b)
            ]
        self.addCleanup(self.remove_fixtures)
        approvals = patch("app.services.memberships.get_settings")
        approvals.start().return_value.enrollment_approvals = {(self.org, self.c.user_id)}
        self.addCleanup(approvals.stop)

    def remove_fixtures(self):
        with connect() as db, db.transaction():
            verify(db, OWNER)
            for table in ("audit_logs", "document_permissions", "documents", "memberships"):
                db.execute(f"DELETE FROM documind.{table} WHERE organization_id=%s", (self.org,))
            db.execute("DELETE FROM organizations WHERE id=%s", (self.org,))
            db.execute("DELETE FROM profiles WHERE id IN (%s,%s,%s)",
                       (self.a.user_id, self.b.user_id, self.c.user_id))


class BaselineAuthorization(MembershipCase):
    def test_runtime_denied_under_0001(self):
        self.use_lab(RUNTIME)
        with self.assertRaises(DatabaseError):
            current_membership(self.a, self.org)
        with self.assertRaises(DatabaseError):
            change_member(self.a, self.org, self.mb, role=None)


class TenantAuthorization(MembershipCase):
    def test_audit_contains_only_bound_actor_and_command_metadata(self):
        self.use_lab(RUNTIME)
        request_id = uuid4()
        with request_context(request_id.hex):
            member = add_member(self.a, self.org, self.c.user_id, Role.EMPLOYEE)
        with connect() as db:
            row = db.execute("""
                SELECT organization_id, actor_id, request_id, event, outcome, metadata
                FROM audit_logs WHERE organization_id=%s
            """, (self.org,)).fetchall()
            self.assertEqual(row, [(self.org, self.ma, request_id, "membership.added", "success",
                                    {"membership_id": str(member), "role": "employee"})])

    def test_role_grant_removal_and_context_cleanup(self):
        engine = self.use_lab(RUNTIME)
        with engine.connect() as connection:
            pid = connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
        member = add_member(self.a, self.org, self.c.user_id, Role.EMPLOYEE)
        self.assert_context_cleared(engine, pid)
        self.assertEqual(current_membership(self.c, self.org).role, Role.EMPLOYEE)
        with self.assertRaises(AuthorizationError):
            change_member(self.c, self.org, member, role=Role.ORG_ADMIN)
        self.assert_context_cleared(engine, pid)
        with connect() as db:
            doc = insert(db, "documents", organization_id=self.org, uploaded_by=self.ma, filename="a")
            grant = insert(db, "document_permissions", organization_id=self.org,
                           member_id=member, document_id=doc, permission="read")
            authorize_document(self.c, self.org, doc, DocumentAction.READ)
            with self.assertRaises(AuthorizationError):
                authorize_document(self.c, self.org, doc, DocumentAction.SUBMIT_VERSION)
            change_member(self.a, self.org, member, role=Role.KB_ADMIN)
            self.assertEqual(current_membership(self.c, self.org).role, Role.KB_ADMIN)
            with self.assertRaises(AuthorizationError):
                change_member(self.c, self.org, self.ma, role=None)
            change_member(self.a, self.org, member, role=None)
            with self.assertRaises(AuthorizationError):
                current_membership(self.c, self.org)
            with self.assertRaises(ValidationError):
                add_member(self.a, self.org, self.c.user_id, Role.ORG_ADMIN)
            self.assertIsNone(db.execute(
                "SELECT id FROM document_permissions WHERE id=%s", (grant,)
            ).fetchone())
            self.assertEqual(db.execute(
                "SELECT count(*) FROM audit_logs WHERE organization_id=%s AND actor_id=%s",
                (self.org, self.ma),
            ).fetchone(), (3,))

    def test_no_admin_loss_with_inactive_profile_or_membership(self):
        self.use_lab(RUNTIME)
        with connect() as db:
            db.execute("UPDATE profiles SET active=false WHERE id=%s", (self.b.user_id,))
            for role in (None, Role.EMPLOYEE, Role.KB_ADMIN):
                with self.assertRaises(AuthorizationError) as caught:
                    change_member(self.a, self.org, self.ma, role=role)
                self.assertEqual(caught.exception.error_code, "membership.last_admin")
            change_member(self.a, self.org, self.mb, role=None)
            db.execute("UPDATE profiles SET active=true WHERE id=%s", (self.b.user_id,))
            with self.assertRaises(AuthorizationError):
                change_member(self.a, self.org, self.ma, role=None)
            self.assertEqual(current_membership(self.a, self.org).role, Role.ORG_ADMIN)

    def test_audit_failure_rolls_back_membership(self):
        self.use_lab(RUNTIME)
        with connect() as db:
            db.execute("ALTER TABLE audit_logs ADD CONSTRAINT lab_reject CHECK (false) NOT VALID")
            try:
                with self.assertRaises(DatabaseError):
                    add_member(self.a, self.org, self.c.user_id, Role.ORG_ADMIN)
            finally:
                db.execute("ALTER TABLE audit_logs DROP CONSTRAINT lab_reject")
        with self.assertRaises(AuthorizationError):
            current_membership(self.c, self.org)

    def test_cross_tenant_admin_cannot_change_foreign_membership(self):
        self.use_lab(RUNTIME)
        with connect() as db, db.transaction():
            other = insert(db, "organizations", slug="lab-" + uuid4().hex, name="Other")
            foreign = insert(db, "memberships", organization_id=other,
                             profile_id=self.a.user_id, role="employee")
        try:
            self.assertEqual(current_membership(self.a, other).role, Role.EMPLOYEE)
            with self.assertRaises(AuthorizationError) as caught:
                change_member(self.a, other, foreign, role=Role.ORG_ADMIN)
            self.assertEqual(caught.exception.status_code, 403)
            for role in (None, Role.ORG_ADMIN):
                with self.assertRaises(AuthorizationError) as caught:
                    change_member(self.a, self.org, foreign, role=role)
                self.assertEqual(caught.exception.status_code, 404)
            self.assertEqual(current_membership(self.a, other).role, Role.EMPLOYEE)
        finally:
            with connect() as db, db.transaction():
                db.execute("DELETE FROM memberships WHERE id=%s AND organization_id=%s", (foreign, other))
                db.execute("DELETE FROM organizations WHERE id=%s", (other,))

    def _race(self, first_target, second_target, error_code):
        engine = self.use_lab(RUNTIME, pool_size=2)
        ready, release = Event(), Event()
        pids = []

        @event.listens_for(engine, "begin")
        def record_pid(conn):
            pids.append(conn.connection.driver_connection.info.backend_pid)

        @event.listens_for(engine, "commit", once=True)
        def pause_before_commit(conn):
            ready.set()
            self.assertTrue(release.wait(10), "Timed out waiting for competing command")

        with connect() as db, ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(change_member, self.a, self.org, first_target, role=None)
            try:
                self.assertTrue(ready.wait(5), "First command did not reach commit")
                second = pool.submit(change_member, self.b, self.org, second_target, role=Role.EMPLOYEE)
                deadline = time.monotonic() + 5
                while len(pids) < 2 or not db.execute(
                    "SELECT %s = ANY(pg_blocking_pids(%s))", (pids[0], pids[1])
                ).fetchone()[0]:
                    if second.done():
                        second.result()
                        self.fail("Second command did not block")
                    self.assertLess(time.monotonic(), deadline, "No PostgreSQL lock wait observed")
                    time.sleep(0.02)
            finally:
                release.set()
            first.result(timeout=12)
            with self.assertRaises(AuthorizationError) as caught:
                second.result(timeout=12)
            self.assertEqual(caught.exception.error_code, error_code)
            self.assertEqual(db.execute(
                "SELECT count(*) FROM memberships WHERE organization_id=%s AND active "
                "AND role='org_admin'", (self.org,)
            ).fetchone(), (1,))
            self.assertEqual(db.execute(
                "SELECT count(*) FROM audit_logs WHERE organization_id=%s", (self.org,)
            ).fetchone(), (1,))

    def test_actor_profile_allows_other_tenant_read_lock_but_blocks_updates(self):
        engine = self.use_lab(RUNTIME)

        @event.listens_for(engine, "commit", once=True)
        def before_commit(connection):
            self.check_shared_lock()

        add_member(self.a, self.org, self.c.user_id, Role.EMPLOYEE)
        self.assertTrue(self.lock_verified)

    def check_shared_lock(self):
        with connect() as db:
            params = (self.a.user_id,)
            query = "SELECT id FROM profiles WHERE id=%s FOR "
            with db.transaction():
                self.assertEqual(db.execute(query + "SHARE NOWAIT", params).fetchone(), params)
            with self.assertRaises(LockNotAvailable), db.transaction():
                db.execute(query + "NO KEY UPDATE NOWAIT", params)
            self.lock_verified = True

    def test_competing_self_removal_and_demotion(self):
        self._race(self.ma, self.mb, "membership.last_admin")

    def test_removed_actor_rechecked_after_wait(self):
        self._race(self.mb, self.ma, "organization.denied")
