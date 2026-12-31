"""Profile behavior under both the baseline and restricted runtime grants."""

import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import URL, Engine, event

from app.auth.tokens import AuthenticatedPrincipal
from app.core.config import Settings
from app.core.exceptions import AuthorizationError
from app.db.postgres import DatabaseError, build_engine
from app.services.profiles import ProfileService
from .local import CA, DB, HOST, OWNER, PORT, RUNTIME, connect, password, verify


class LabCase(unittest.TestCase):
    def use_lab(self, role: str, pool_size: int = 1) -> Engine:
        """Exercise production session_scope with verified lab connections."""
        url = URL.create("postgresql+psycopg", role, password(role), HOST, PORT, DB)
        settings = Settings(_env_file=None, db_ssl_root_cert=str(CA),
                            db_pool_size=pool_size, db_max_overflow=0, db_statement_timeout_ms=10000)
        engine = build_engine(url, settings)
        self.addCleanup(engine.dispose)

        @event.listens_for(engine, "begin")
        def guard(connection):
            verify(connection.connection.driver_connection, role)

        target = patch("app.db.postgres.get_engine", return_value=engine)
        target.start()
        self.addCleanup(target.stop)
        return engine

    def assert_context_cleared(self, engine: Engine, pid: int) -> None:
        # Inspect the actual pooled session before SQLAlchemy's begin hook
        # can shadow leftover values with the next transaction's empty settings.
        raw = engine.raw_connection()
        try:
            db = raw.driver_connection
            verify(db, RUNTIME)
            row = db.execute("""
                SELECT pg_backend_pid(),
                       NULLIF(current_setting('app.current_profile_id', true), ''),
                       NULLIF(current_setting('app.current_organization_id', true), ''),
                       NULLIF(current_setting('app.profile_only', true), '')
            """).fetchone()
            self.assertEqual(tuple(row), (pid, None, None, None))
        finally:
            raw.close()

class ProfileCase(LabCase):
    def setUp(self):
        self.principal = AuthenticatedPrincipal(uuid4())
        self.service = ProfileService()


class Profiles(ProfileCase):
    def test_concurrent_first_login_reads_committed_winner(self):
        engine = self.use_lab(RUNTIME)
        with engine.connect() as connection:
            pid = connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
            self.assertEqual(connection.get_isolation_level(), "READ COMMITTED")
        params = (self.principal.user_id,)
        with connect() as first, ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with first.transaction():
                    created = first.execute(
                        "INSERT INTO documind.profiles (id) VALUES (%s) RETURNING created_at",
                        params,
                    ).fetchone()[0]
                    future = pool.submit(self.service.provision_profile, self.principal)
                    deadline = time.monotonic() + 5
                    while not first.execute(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", (pid,)
                    ).fetchone()[0]:
                        if future.done():
                            future.result()
                            self.fail("Provisioning did not wait for the first insert")
                        self.assertLess(time.monotonic(), deadline, "No conflicting insert observed")
                        time.sleep(0.02)
                profile = future.result(timeout=12)
                self.assertEqual((profile.id, profile.created_at), (params[0], created))
                self.assertTrue(profile.active)
                self.assertIsNone(profile.display_name)
                self.assert_context_cleared(engine, pid)
                self.assertEqual(first.execute(
                    "SELECT count(*) FROM documind.profiles WHERE id = %s", params
                ).fetchone(), (1,))
            finally:
                # Close the worker transaction before removing this test's synthetic ID.
                pool.shutdown(wait=True)
                verify(first, OWNER)
                first.execute("DELETE FROM documind.profiles WHERE id = %s", params)

    def test_onboarding_without_membership_and_inactive_denial(self):
        engine = self.use_lab(RUNTIME)
        with engine.connect() as connection:
            pid = connection.exec_driver_sql("SELECT pg_backend_pid()").scalar_one()
        params = (self.principal.user_id,)
        with connect() as db:
            try:
                profile = self.service.provision_profile(self.principal)
                self.assertEqual((profile.id, profile.active, profile.display_name),
                                 (params[0], True, None))
                updated = self.service.update_profile(self.principal, "  O'Neil  ")
                self.assertEqual(updated.display_name, "O'Neil")
                existing = self.service.provision_profile(self.principal)
                self.assertEqual((existing.created_at, existing.display_name),
                                 (profile.created_at, "O'Neil"))
                self.assertEqual(db.execute(
                    "SELECT count(*) FROM documind.memberships WHERE profile_id = %s", params
                ).fetchone(), (0,))
                db.execute("UPDATE documind.profiles SET active = false WHERE id = %s", params)
                with self.assertRaises(AuthorizationError):
                    self.service.provision_profile(self.principal)
                with self.assertRaises(AuthorizationError):
                    self.service.get_profile(self.principal)
                with self.assertRaises(AuthorizationError):
                    self.service.update_profile(self.principal, "Changed")
                self.assert_context_cleared(engine, pid)
                self.assertEqual(db.execute(
                    "SELECT active, display_name FROM documind.profiles WHERE id = %s", params
                ).fetchone(), (False, "O'Neil"))
            finally:
                verify(db, OWNER)
                db.execute("DELETE FROM documind.profiles WHERE id = %s", params)


class BaselineProfiles(ProfileCase):
    def test_runtime_fails_closed_before_policy_migration(self):
        self.use_lab(RUNTIME)
        with self.assertRaises(DatabaseError) as caught:
            self.service.provision_profile(self.principal)
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(caught.exception.message, "PostgreSQL operation failed.")
        with connect() as db:
            self.assertIsNone(db.execute(
                "SELECT id FROM documind.profiles WHERE id = %s", (self.principal.user_id,)
            ).fetchone())
