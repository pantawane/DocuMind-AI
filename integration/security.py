"""Phase 4.7. The owner only prepares and removes known synthetic fixtures."""

from contextlib import contextmanager
from uuid import UUID, uuid4

import psycopg
from sqlalchemy import text

from app.auth.tokens import AuthenticatedPrincipal
from app.core.exceptions import AuthorizationError
from app.db.postgres import DatabaseError, session_scope
from app.services.authorization import authorize_conversation, tenant_transaction
from .fixtures import Tenant, remove_tenants, vector
from .local import OWNER, RUNTIME, connect
from .profiles import LabCase
from .rehearsal import TABLES


def bind(db, profile, org, mode=""):
    db.execute("""
        SELECT set_config('app.current_profile_id', %s, true),
               set_config('app.current_organization_id', %s, true),
               set_config('app.profile_only', %s, true)
    """, (str(profile), str(org), mode))


class RuntimeSecurity(LabCase):
    def setUp(self):
        with connect() as db, db.transaction():
            self.a, self.b = Tenant(db), Tenant(db)
            for t in (self.a, self.b):
                t.populate()
                db.execute("UPDATE document_versions SET active=true WHERE id=%s", (t.version,))
            self.admin = self.a.add("memberships", profile_id=self.b.profile, role="org_admin")
            self.chat = self.one(db, "conversations", self.a.org)
            self.answer = self.one(db, "messages", self.a.org)
            self.chunk = self.one(db, "document_chunks", self.a.org)
            self.user = self.a.add("messages", conversation_id=self.chat, sequence_no=2,
                                   role="user", body="Question")
        self.addCleanup(remove_tenants, [self.a.org, self.b.org], [self.a.profile, self.b.profile])

    def one(self, db, table, org):
        return db.execute(f"SELECT id FROM {table} WHERE organization_id=%s", (org,)).fetchone()[0]

    @contextmanager
    def runtime(self, admin=False):
        with connect(RUNTIME) as db, db.transaction(force_rollback=True):
            bind(db, self.b.profile if admin else self.a.profile, self.a.org)
            yield db

    def ids(self, db, table):
        return {row[0] for row in db.execute(f"SELECT id FROM documind.{table}")}

    def invisible(self, db):
        for table in TABLES:
            with self.subTest(table=table):
                self.assertEqual(self.ids(db, table), set())

    def reject(self, db, query, params=None):
        with self.subTest(query=query), self.assertRaises(psycopg.errors.InsufficientPrivilege):
            with db.transaction(force_rollback=True):
                db.execute(query, params)

    def test_missing_partial_invalid_and_unrelated_identity(self):
        with connect(RUNTIME) as db, db.transaction(force_rollback=True):
            self.invisible(db)
            for subject, org in (("", ""), ("", self.a.org), (self.a.profile, ""),
                                 ("bad", self.a.org), (self.a.profile, "bad"),
                                 (UUID(int=0), self.a.org), (self.a.profile, UUID(int=0)),
                                 (self.a.profile, self.b.org), (uuid4(), self.b.org)):
                with self.subTest(subject=subject, org=org):
                    bind(db, subject, org)
                    self.invisible(db)
                    self.reject(db, "INSERT INTO profiles(id) VALUES (%s)", (uuid4(),))
                    with self.assertRaises(psycopg.Error) as caught, db.transaction():
                        db.execute("SELECT documind.manage_member('remove',%s,NULL,%s)",
                                   (self.admin, uuid4()))
                    self.assertEqual(caught.exception.sqlstate, "DM403")

    def test_effective_privileges_and_no_escalation(self):
        with self.runtime(admin=True) as db:
            self.assertEqual(db.execute("""
                SELECT current_user, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls,
                       rolreplication, has_database_privilege(current_database(),'CREATE,TEMP'),
                       has_schema_privilege('documind','CREATE')
                FROM pg_roles WHERE rolname=current_user
            """).fetchone(), (RUNTIME,) + (False,) * 7)
            self.assertFalse(db.execute("""
                SELECT FROM pg_auth_members WHERE member=current_user::regrole
            """).fetchall())
            for table in TABLES:
                with self.subTest(table=table):
                    self.assertEqual(db.execute("""
                        SELECT row_security_active(oid), relowner=current_user::regrole,
                               has_table_privilege(oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                        FROM pg_class WHERE oid=%s::regclass
                    """, ("documind." + table,)).fetchone(), (True, False, False))
                    self.reject(db, f"TRUNCATE documind.{table}")
            self.assertEqual(db.execute("""
                SELECT table_name, column_name, privilege_type
                FROM information_schema.column_privileges
                WHERE table_schema='documind' AND grantee=current_user
                  AND privilege_type <> 'SELECT' ORDER BY column_name
            """).fetchall(), [("profiles", "display_name", "UPDATE"), ("profiles", "id", "INSERT")])
            for query in (
                "SET ROLE dm_test_owner", "SET ROLE documind_reader", "SET ROLE documind_commands",
                "GRANT dm_test_owner TO documind_runtime", "ALTER ROLE documind_runtime BYPASSRLS",
                "CREATE SCHEMA forbidden", "CREATE TABLE documind.forbidden (i int)",
                "CREATE TEMP TABLE forbidden (i int)", "SELECT * FROM documind.alembic_version",
                "SELECT object_key FROM document_versions", "UPDATE memberships SET role='org_admin'",
                "UPDATE organizations SET active=false", "UPDATE audit_logs SET event='changed'",
                "DELETE FROM audit_logs", "INSERT INTO audit_logs DEFAULT VALUES",
                "UPDATE ingestion_jobs SET state='running'", "DELETE FROM document_permissions",
                "UPDATE documents SET organization_id=gen_random_uuid()",
                "UPDATE conversations SET owner_id=gen_random_uuid()",
                "INSERT INTO conversations (owner_id,organization_id) VALUES (gen_random_uuid(),gen_random_uuid())",
                "INSERT INTO messages DEFAULT VALUES", "INSERT INTO citations DEFAULT VALUES",
                "INSERT INTO feedback DEFAULT VALUES", "INSERT INTO document_chunks DEFAULT VALUES",
            ):
                self.reject(db, query)

    def test_denial_survives_rollback_and_rechecks_actor(self):
        from app.auth.permissions import TenantDenial
        from app.observability.tracing import request_context
        from app.services.security_audit import AuditEvent, security_audit

        self.use_lab(RUNTIME)
        request = uuid4()
        with self.assertRaises(TenantDenial) as caught:
            authorize_conversation(AuthenticatedPrincipal(user_id=self.a.profile), self.a.org, uuid4())
        with request_context(request.hex):
            security_audit.record(AuditEvent.AUTHORIZATION_DENIED, caught.exception.context)
        with self.runtime() as db:
            self.assertFalse(db.execute("SELECT * FROM audit_logs").fetchall())
            for member in (self.b.member, self.admin, UUID(int=0)):
                self.assertFalse(db.execute("SELECT documind.record_denial(%s,%s,1)",
                                            (member, request)).fetchone()[0])
        with self.runtime(admin=True) as db:
            self.assertEqual(db.execute(
                "SELECT actor_id, event, outcome, metadata FROM audit_logs WHERE request_id=%s",
                (request,),
            ).fetchall(), [(self.a.member, "authorization.denied", "denied", {})])

    def test_private_helpers_and_no_api_grants(self):
        with connect() as db:
            self.assertEqual(db.execute("""
                SELECT proname, pg_get_userbyid(proowner), prosecdef, proconfig
                FROM pg_proc WHERE pronamespace='documind'::regnamespace ORDER BY proname
            """).fetchall(), [
                (name, role, True, ["search_path=pg_catalog, pg_temp"]) for name, role in (
                    ("active_actor", "documind_reader"), ("manage_member", "documind_commands"),
                    ("readable_answer", "documind_reader"), ("record_denial", "documind_commands"))
            ])
            self.assertEqual(db.execute("""
                SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated','service_role')
                AND (has_schema_privilege(oid, 'documind','USAGE,CREATE')
                  OR EXISTS (SELECT FROM pg_proc p WHERE p.pronamespace='documind'::regnamespace
                             AND has_function_privilege(pg_roles.oid,p.oid,'EXECUTE'))
                  OR EXISTS (SELECT FROM pg_class c WHERE c.relnamespace='documind'::regnamespace
                             AND relkind='r' AND has_any_column_privilege(pg_roles.oid,c.oid,
                                 'SELECT,INSERT,UPDATE,REFERENCES')))
            """).fetchall(), [])
            self.assertCountEqual(db.execute("""
                SELECT rolname FROM pg_roles WHERE rolname IN ('documind_reader','documind_commands')
                  AND NOT (rolcanlogin OR rolbypassrls OR rolsuper OR rolcreaterole
                           OR has_schema_privilege(oid,'documind','CREATE'))
            """).fetchall(), [("documind_reader",), ("documind_commands",)])

    def test_runtime_engine_rejects_owner_credentials(self):
        self.use_lab(OWNER)
        with self.assertRaises(DatabaseError), session_scope() as session:
            session.execute(text("SELECT id FROM documind.profiles"))

    def test_routine_independently_checks_authority_and_no_self_promotion(self):
        with self.runtime() as db:
            for subject, operation, target, role in (
                (self.a.profile, "change", self.a.member, "org_admin"),
                (self.b.profile, "add", self.b.profile, "org_admin"),
                (self.b.profile, "change", self.admin, "org_admin"),
                (self.b.profile, "remove", self.a.member, "org_admin"),
            ):
                bind(db, subject, self.a.org)
                with self.assertRaises(psycopg.Error) as caught, db.transaction():
                    db.execute("SELECT documind.manage_member(%s,%s,%s,%s)",
                               (operation, target, role, uuid4()))
                self.assertEqual(caught.exception.sqlstate, "DM403")

    def test_inactive_chain_immediately_denies_all_rows(self):
        with self.runtime() as db, connect() as owner:
            for table, key in (("memberships", self.a.member), ("profiles", self.a.profile),
                               ("organizations", self.a.org)):
                self.assertEqual(self.ids(db, "memberships"), {self.a.member})
                owner.execute(f"UPDATE {table} SET active=false WHERE id=%s", (key,))
                self.invisible(db)
                owner.execute(f"UPDATE {table} SET active=true WHERE id=%s", (key,))

    def test_profile_only_ownership_and_column_guards(self):
        with self.runtime() as db:
            bind(db, self.a.profile, "", "1")
            for table in TABLES:
                self.assertEqual(self.ids(db, table), {self.a.profile} if table == "profiles" else set())
            self.reject(db, "INSERT INTO profiles(id) VALUES (%s)", (uuid4(),))
            self.reject(db, "INSERT INTO profiles(id,active) VALUES (%s,true)", (uuid4(),))
            self.reject(db, "UPDATE profiles SET active=true")
            self.reject(db, "UPDATE profiles SET id=gen_random_uuid()")
            self.reject(db, "DELETE FROM profiles")
            self.assertEqual(db.execute("UPDATE profiles SET display_name='forged' WHERE id=%s",
                                        (self.b.profile,)).rowcount, 0)
            bind(db, self.a.profile, self.a.org)
            self.assertEqual(db.execute("UPDATE profiles SET display_name='tenant'").rowcount, 0)

    def test_dual_membership_admin_and_employee_visibility(self):
        with self.runtime(admin=True) as db, connect() as owner:
            self.assertEqual(self.ids(db, "memberships"), {self.admin})
            self.assertEqual(self.ids(db, "profiles"), {self.b.profile})
            self.assertEqual(self.ids(db, "organizations"), {self.a.org})
            self.assertEqual(self.ids(db, "documents"), {self.a.doc})
            for table in ("audit_logs", "ingestion_jobs", "document_permissions"):
                self.assertEqual(self.ids(db, table), {self.one(owner, table, self.a.org)})
            for table in ("conversations", "messages", "citations", "feedback"):
                self.assertFalse(self.ids(db, table))
            self.assertFalse(db.execute("SELECT documind.readable_answer(%s)", (self.answer,)).fetchone()[0])
            owner.execute("UPDATE memberships SET role='kb_admin' WHERE id=%s", (self.admin,))
            self.assertFalse(self.ids(db, "audit_logs"))
            self.assertTrue(self.ids(db, "ingestion_jobs"))
            bind(db, self.b.profile, self.b.org)
            self.assertEqual(self.ids(db, "memberships"), {self.b.member})
            self.assertEqual(self.ids(db, "documents"), {self.b.doc})
            self.assertEqual(self.ids(db, "messages"), {self.one(owner, "messages", self.b.org)})
            for table in ("audit_logs", "ingestion_jobs"):
                self.assertFalse(self.ids(db, table))

    def test_candidate_filtering_and_source_revocation(self):
        with self.runtime() as db, connect() as owner:
            self.a.conn = owner
            restricted = self.a.add("documents", uploaded_by=self.a.member, filename="private")
            version = self.a.new_version(1, document_id=restricted, active=True)
            secret = self.a.add("document_chunks", version_id=version, position=0,
                                body="falcon", embedding=vector(0, 1), model="synthetic", revision="1")
            self.assertEqual(self.ids(db, "document_chunks"), {self.chunk})
            self.assertEqual(db.execute("""
                SELECT id FROM document_chunks WHERE search @@ plainto_tsquery('english','falcon')
                ORDER BY embedding OPERATOR(extensions.<=>) %s::extensions.vector LIMIT 1
            """, (vector(0, 1),)).fetchall(), [(self.chunk,)])
            self.assertEqual(self.ids(db, "messages"), {self.user, self.answer})
            self.assertTrue(self.ids(db, "feedback"))
            self.assertTrue(self.ids(db, "citations"))
            self.a.add("citations", message_id=self.answer, ordinal=2, chunk_id=secret)
            self.assert_hidden_answer(db)
            grant = self.a.add("document_permissions", member_id=self.a.member,
                               document_id=restricted, permission="write")
            self.assertEqual(self.ids(db, "document_chunks"), {self.chunk, secret})
            self.assertEqual(len(self.ids(db, "citations")), 2)
            self.assertIn(self.answer, self.ids(db, "messages"))
            owner.execute("DELETE FROM document_permissions WHERE id=%s", (grant,))
            self.assert_hidden_answer(db)
            self.assertEqual(self.ids(db, "document_chunks"), {self.chunk})
            for table, key in (("documents", self.a.doc), ("document_versions", self.a.version)):
                owner.execute(f"UPDATE {table} SET active=false WHERE id=%s", (key,))
                self.assertFalse(self.ids(db, "document_chunks"))
                owner.execute(f"UPDATE {table} SET active=true WHERE id=%s", (key,))

    def assert_hidden_answer(self, db):
        self.assertEqual(self.ids(db, "messages"), {self.user})
        self.assertFalse(self.ids(db, "citations"))
        self.assertFalse(self.ids(db, "feedback"))

    def test_web_missing_provenance_and_inactive_chat(self):
        with self.runtime() as db, connect() as owner:
            self.a.conn = owner
            owner.execute("DELETE FROM citations WHERE message_id=%s", (self.answer,))
            self.assert_hidden_answer(db)
            self.a.add("citations", message_id=self.answer, ordinal=1, web_url="https://example.invalid")
            self.assert_hidden_answer(db)
            owner.execute("UPDATE organizations SET allow_web=true WHERE id=%s", (self.a.org,))
            self.assertIn(self.answer, self.ids(db, "messages"))
            owner.execute("UPDATE conversations SET active=false WHERE id=%s", (self.chat,))
            for table in ("conversations", "messages", "citations", "feedback"):
                self.assertFalse(self.ids(db, table))

    def test_misattributed_feedback_and_incomplete_sources(self):
        with self.runtime() as db, connect() as owner:
            owner.execute("UPDATE feedback SET member_id=%s WHERE message_id=%s",
                          (self.admin, self.answer))
            self.assertFalse(self.ids(db, "feedback"))
            self.assertIn(self.answer, self.ids(db, "messages"))
            owner.execute("UPDATE citations SET ordinal=2 WHERE message_id=%s", (self.answer,))
            self.assert_hidden_answer(db)

    def test_reuse_after_commit_denial_sql_error_and_session_pollution(self):
        engine = self.use_lab(RUNTIME)
        a, b = AuthenticatedPrincipal(self.a.profile), AuthenticatedPrincipal(self.b.profile)
        with tenant_transaction(a, self.a.org) as session:
            pid = session.scalar(text("SELECT pg_backend_pid()"))
            self.assertEqual(session.scalar(text("SELECT id FROM documind.conversations")), self.chat)
        self.assert_context_cleared(engine, pid)
        with self.assertRaises(AuthorizationError):
            authorize_conversation(b, self.a.org, self.chat)
        self.assert_context_cleared(engine, pid)
        with self.assertRaises(DatabaseError):
            with tenant_transaction(a, self.a.org) as session:
                session.execute(text("SELECT 1/0"))
        self.assert_context_cleared(engine, pid)
        with engine.begin() as conn:
            conn.execute(text("SELECT set_config('app.current_profile_id', :uid, false), "
                              "set_config('app.current_organization_id', :org, false)"),
                         {"uid": str(self.a.profile), "org": str(self.a.org)})
        with session_scope() as session:
            self.assertEqual(session.scalar(text("SELECT pg_backend_pid()")), pid)
            self.assertIsNone(session.scalar(text("SELECT id FROM documind.messages")))
        with tenant_transaction(b, self.b.org) as session:
            self.assertEqual(session.scalar(text("SELECT id FROM documind.memberships")), self.b.member)
