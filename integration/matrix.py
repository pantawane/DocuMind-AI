"""Phase 4.10. Compare real runtime access with the 0002 operation matrix."""

from uuid import UUID, uuid4

import psycopg
from sqlalchemy import text

from app.auth.tokens import AuthenticatedPrincipal
from app.db.postgres import session_scope
from app.services.authorization import tenant_transaction
from .actors import AccessCase
from .fixtures import insert
from .local import OWNER, RUNTIME, connect
from .rehearsal import TABLES
from .security import bind

ROOTS = {"profiles", "organizations", "memberships"}
CONTENT = {"documents", "document_versions", "document_chunks", "document_permissions"}
PRIVATE = {"conversations", "messages", "citations", "feedback"}
EMPLOYEE = ROOTS | CONTENT | PRIVATE
KB = ROOTS | CONTENT | {"ingestion_jobs"}
ADMIN = KB | {"audit_logs"}

# Independent allowlist. A new column must be reviewed before runtime can read it.
READABLE = {
    "profiles": "id display_name active created_at",
    "organizations": "id name active allow_web",
    "memberships": "id organization_id profile_id active role",
    "documents": "id organization_id active filename",
    "document_versions": "id organization_id document_id version_no active status",
    "document_chunks": "id organization_id version_id position body page section embedding model revision search",
    "document_permissions": "id organization_id document_id member_id permission",
    "ingestion_jobs": "id organization_id version_id state updated_at",
    "conversations": "id organization_id owner_id active title",
    "messages": "id organization_id conversation_id role body sequence_no",
    "citations": "id organization_id message_id ordinal chunk_id web_url",
    "feedback": "id organization_id message_id member_id rating note",
    "audit_logs": "id organization_id actor_id request_id event outcome duration_ms metadata created_at",
}


class AccessMatrix(AccessCase):
    def test_exact_visibility_for_every_identity_and_table(self) -> None:
        self.assertEqual(EMPLOYEE | ADMIN, set(TABLES))
        for rows in (self.rows_a, self.rows_b):
            self.assertEqual(set(rows), set(TABLES))
        cases = (
            ("employee A", self.a, self.rows_a, EMPLOYEE),
            ("employee B", self.b, self.rows_b, EMPLOYEE),
            ("admin A", self.admin_a, self.rows_a, ADMIN),
            ("admin B", self.admin_b, self.rows_b, ADMIN),
            ("kb", self.kb, self.rows_a, KB),
            ("dual A", self.dual_a, self.rows_a, KB),
            ("dual B without grants", self.dual_b, self.rows_b, ROOTS),
            ("inactive member", self.inactive_member, self.rows_a, set()),
            ("inactive profile", self.inactive_profile, self.rows_a, set()),
            ("foreign admin", self.admin_a, self.rows_b, set()),
        )
        with connect(RUNTIME) as db:
            for label, actor, rows, allowed in cases:
                with db.transaction(force_rollback=True):
                    bind(db, actor.profile, rows["organizations"])
                    expected = dict(rows, profiles=actor.profile, memberships=actor.member)
                    for table in TABLES:
                        with self.subTest(identity=label, table=table):
                            # An unrestricted SELECT must succeed, including for empty results.
                            actual = db.execute(f"SELECT id FROM documind.{table}").fetchall()
                            self.assertEqual(actual, [(expected[table],)] if table in allowed else [])

    def denied(self, db: psycopg.Connection, sql: str, params: tuple = (),
               state: str = "42501") -> str:
        with self.assertRaises(psycopg.Error) as caught, db.transaction(force_rollback=True):
            db.execute(sql, params)
        self.assertEqual(caught.exception.sqlstate, state)
        return caught.exception.diag.message_primary

    def check_direct_writes(self, db: psycopg.Connection, table: str, key: UUID, org: UUID) -> None:
        self.denied(db, f"DELETE FROM documind.{table} WHERE id=%s", (key,))
        if table == "profiles":
            # A permitted column, filtered by the profile-only UPDATE policy.
            self.assertEqual(db.execute(
                "UPDATE profiles SET display_name='other' WHERE id=%s", (key,)
            ).rowcount, 0)
            reason = self.denied(db, "INSERT INTO profiles(id) VALUES (%s)", (uuid4(),))
            self.assertIn("row-level security", reason)
            return
        col = "id" if table == "organizations" else "organization_id"
        other = self.b.org if org == self.a.org else self.a.org
        self.denied(db, f"INSERT INTO documind.{table} ({col}) VALUES (%s)", (org,))
        self.denied(db, f"UPDATE documind.{table} SET {col}=%s WHERE id=%s", (other, key))

    def test_direct_dml_on_own_and_foreign_rows(self) -> None:
        with connect(RUNTIME) as db, db.transaction(force_rollback=True):
            for actor in (self.a, self.admin_a):
                bind(db, actor.profile, self.a.org)
                for rows in (self.rows_a, self.rows_b):
                    for table, key in rows.items():
                        with self.subTest(actor=actor.member, tenant=rows["organizations"], table=table):
                            self.check_direct_writes(db, table, key, rows["organizations"])
            bind(db, self.a.profile, self.a.org)
            self.denied(db, "UPDATE organizations SET allow_web=true WHERE id=%s", (self.a.org,))
            self.denied(db, "UPDATE conversations SET owner_id=%s WHERE id=%s",
                        (self.admin_a.member, self.rows_a["conversations"]))
            self.denied(db, "INSERT INTO documents(organization_id,uploaded_by,filename) "
                            "VALUES (%s,%s,'sample.txt')", (self.b.org, self.b.member))

    def test_existing_and_proposed_profile_ownership(self) -> None:
        with connect(RUNTIME) as db, db.transaction(force_rollback=True):
            bind(db, self.newcomer, "", "1")
            reason = self.denied(db, "INSERT INTO profiles(id) VALUES (%s)", (uuid4(),))
            self.assertIn("row-level security", reason)
            db.execute("INSERT INTO profiles(id) VALUES (%s)", (self.newcomer,))
            self.assertEqual(db.execute(
                "UPDATE profiles SET display_name='Own' RETURNING id,display_name"
            ).fetchall(), [(self.newcomer, "Own")])
            self.denied(db, "UPDATE profiles SET id=%s WHERE id=%s", (uuid4(), self.newcomer))
            bind(db, self.a.profile, "", "1")
            self.assertEqual(db.execute("UPDATE profiles SET display_name='Other' WHERE id=%s",
                                        (self.newcomer,)).rowcount, 0)
            bind(db, self.newcomer, "", "1")
            self.assertEqual(db.execute("SELECT display_name FROM profiles").fetchall(), [("Own",)])

    def test_membership_command_rechecks_role_tenant_and_last_admin(self) -> None:
        query = "SELECT documind.manage_member(%s,%s,%s,%s)"
        with connect(RUNTIME) as db, db.transaction(force_rollback=True):
            for actor, target, role, state in (
                (self.a, self.a.member, "org_admin", "DM403"),
                (self.kb, self.a.member, "org_admin", "DM403"),
                (self.admin_a, self.b.member, "kb_admin", "DM404"),
                (self.admin_a, self.b.member, None, "DM404"),
                (self.admin_a, self.admin_a.member, None, "DMLAD"),
                (self.admin_a, self.admin_a.member, "employee", "DMLAD"),
            ):
                with self.subTest(actor=actor.member, target=target, role=role):
                    bind(db, actor.profile, self.a.org)
                    operation = "change" if role else "remove"
                    self.denied(db, query, (operation, target, role, uuid4()), state)
            bind(db, self.admin_a.profile, self.a.org)
            result = db.execute(query, ("change", self.a.member, "kb_admin", uuid4()))
            self.assertEqual(result.fetchone(), (self.a.member,))
            for tenant, role in ((self.a, "kb_admin"), (self.b, "employee")):
                bind(db, tenant.profile, tenant.org)
                self.assertEqual(db.execute("SELECT role FROM memberships").fetchall(), [(role,)])

    def test_feedback_requires_visible_assistant_and_current_source(self) -> None:
        rows = self.rows_a
        with connect() as owner, owner.transaction():
            for number, role in enumerate(("user", "system"), start=2):
                msg = insert(owner, "messages", organization_id=self.a.org,
                             conversation_id=rows["conversations"], sequence_no=number,
                             role=role, body="Synthetic")
                insert(owner, "feedback", organization_id=self.a.org,
                       message_id=msg, member_id=self.a.member, rating=1)
        with connect(RUNTIME) as db, db.transaction(force_rollback=True), connect() as owner:
            bind(db, self.a.profile, self.a.org)
            self.assertEqual(owner.execute("SELECT count(*) FROM feedback WHERE organization_id=%s",
                                           (self.a.org,)).fetchone(), (3,))
            for table in ("feedback", "citations", "document_chunks"):
                self.assertEqual(db.execute(f"SELECT id FROM {table}").fetchall(), [(rows[table],)])
            self.assertEqual(owner.execute("DELETE FROM document_permissions WHERE id=%s",
                                           (rows["document_permissions"],)).rowcount, 1)
            for table in ("feedback", "citations", "document_chunks"):
                self.assertEqual(db.execute(f"SELECT id FROM {table}").fetchall(), [])
            self.assertEqual(db.execute("SELECT role FROM messages").fetchall(), [("user",)])

    def test_pool_reuse_after_application_exception(self) -> None:
        engine = self.use_lab(RUNTIME)
        with self.assertRaisesRegex(RuntimeError, "synthetic interruption"):
            with tenant_transaction(AuthenticatedPrincipal(self.a.profile), self.a.org) as session:
                pid = session.scalar(text("SELECT pg_backend_pid()"))
                self.assertEqual(session.scalar(text("SELECT id FROM documind.messages")),
                                 self.rows_a["messages"])
                raise RuntimeError("synthetic interruption")
        self.assert_context_cleared(engine, pid)
        with session_scope() as session:
            self.assertEqual(session.scalar(text("SELECT pg_backend_pid()")), pid)
            for table in TABLES:
                self.assertEqual(session.execute(text(f"SELECT id FROM documind.{table}")).all(), [])
        with tenant_transaction(AuthenticatedPrincipal(self.b.profile), self.b.org) as session:
            self.assertEqual(session.scalar(text("SELECT pg_backend_pid()")), pid)
            self.assertEqual(session.execute(text("SELECT id FROM documind.messages")).all(),
                             [(self.rows_b["messages"],)])
        self.assert_context_cleared(engine, pid)

    def test_effective_column_privileges(self) -> None:
        self.assertEqual(set(READABLE), set(TABLES))
        expected = {(table, column, "SELECT") for table, names in READABLE.items()
                    for column in names.split()}
        expected.update({("profiles", "id", "INSERT"), ("profiles", "display_name", "UPDATE")})
        with connect(RUNTIME) as db:
            actual = db.execute("""
                SELECT c.relname, a.attname, op
                FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
                CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS op
                WHERE c.relnamespace='documind'::regnamespace AND c.relkind='r'
                  AND a.attnum>0 AND NOT a.attisdropped
                  AND has_column_privilege(c.oid, a.attnum, op)
            """).fetchall()
            self.assertSetEqual(set(actual), expected)

    def test_effective_ownership_grants_and_revision_isolation(self) -> None:
        with connect(RUNTIME) as db, db.transaction(force_rollback=True):
            bind(db, self.admin_a.profile, self.a.org)
            self.assertEqual(db.execute("""
                SELECT current_user, session_user, pg_get_userbyid(nspowner),
                       has_schema_privilege(oid,'USAGE')
                FROM pg_namespace WHERE nspname='documind'
            """).fetchone(), (RUNTIME, RUNTIME, OWNER, True))
            self.assertEqual(db.execute("""
                SELECT rolname FROM pg_roles WHERE rolname <> current_user
                  AND (pg_has_role(oid,'MEMBER') OR pg_has_role(oid,'SET'))
            """).fetchall(), [])
            self.assertEqual(db.execute("""
                SELECT nspname FROM pg_namespace WHERE has_schema_privilege(oid,'CREATE')
            """).fetchall(), [])
            self.assertEqual(db.execute("""
                SELECT relname FROM pg_class WHERE relnamespace='documind'::regnamespace
                  AND relowner <> %s::regrole
            """, (OWNER,)).fetchall(), [])
            self.assertEqual(db.execute("""
                SELECT has_table_privilege(oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN'),
                       has_any_column_privilege(oid,'SELECT,INSERT,UPDATE,REFERENCES')
                FROM pg_class WHERE oid='documind.alembic_version'::regclass
            """).fetchone(), (False, False))
            for statement in (
                "SELECT version_num FROM alembic_version",
                "UPDATE alembic_version SET version_num='lab'",
                "DELETE FROM alembic_version",
                "INSERT INTO alembic_version VALUES ('lab')",
                "ALTER TABLE documind.profiles ADD COLUMN lab text",
                "CREATE FUNCTION documind.lab() RETURNS int LANGUAGE SQL AS 'SELECT 1'",
                "ALTER TABLE documind.documents DISABLE ROW LEVEL SECURITY",
            ):
                with self.subTest(statement=statement):
                    self.denied(db, statement)
