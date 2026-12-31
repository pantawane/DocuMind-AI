"""Explicit integration suite. All fixtures are synthetic."""
import unittest

from .fixtures import DatabaseCase, Tenant, vector
from .local import ADMIN, OWNER, RUNTIME, connect, verify
from .rehearsal import TABLES, check


class Schema(unittest.TestCase):
    def test_live_inventory_rls_and_autogeneration(self):
        columns, _, indexes = check()
        fields = {name: (kind, generated) for table, name, kind, _, generated, _ in columns
                  if table == "document_chunks"}
        self.assertEqual(fields["embedding"][0], "extensions.vector(384)")
        self.assertEqual(fields["search"], ("tsvector", "s"))
        definitions = {name: ddl for _, name, ddl in indexes}
        self.assertIn("USING gin (search)", definitions["ix_document_chunks_search"])
        self.assertFalse(any("USING hnsw" in ddl for ddl in definitions.values()))


class Tenancy(DatabaseCase):
    def test_all_composite_foreign_keys(self):
        self.a.populate()
        other = Tenant(self.db)
        other.populate()
        keys = self.db.execute("""
            SELECT c.conname, child.relname, a.attname, parent.relname
              FROM pg_constraint c JOIN pg_class child ON child.oid=c.conrelid
              JOIN pg_class parent ON parent.oid=c.confrelid
              JOIN pg_attribute a ON a.attrelid=child.oid AND a.attnum=c.conkey[2]
             WHERE c.connamespace='documind'::regnamespace AND c.contype='f'
               AND cardinality(c.conkey)=2 ORDER BY c.conname
        """).fetchall()
        self.assertEqual(len(keys), 13)
        for name, child, column, parent in keys:
            with self.subTest(constraint=name):
                self.assertIn(child, TABLES)
                self.assertIn(parent, TABLES)
                self.assertIn(column, TABLES[child].columns)
                foreign_id, = self.db.execute(
                    f"SELECT id FROM {parent} WHERE organization_id=%s", (other.org,)
                ).fetchone()
                self.reject("23503", name, self.db.execute,
                            f"UPDATE {child} SET {column}=%s WHERE organization_id=%s",
                            (foreign_id, self.a.org))


class Documents(DatabaseCase):
    def test_duplicate_version(self):
        self.reject("23505", "uq_document_versions_organization_id_document_id_version_no",
                    self.a.new_version, 1)

    def test_digest(self):
        for value in ("a"*63, "z"*64, "A"*64):
            self.reject("23514", "ck_document_versions_sha256_format",
                        self.a.new_version, 2, sha256=value)

    def test_status(self):
        self.reject("23514", "ck_document_versions_status", self.a.new_version, 2,
                    status="published")

    def test_multiple_active(self):
        self.a.new_version(2, active=True)
        self.reject("23505", "uq_document_versions_active", self.a.new_version, 3, active=True)

    def test_activation_rollback(self):
        previous = self.a.new_version(2, active=True)
        pending = self.a.new_version(3, status="pending")

        def switch():
            self.db.execute("SELECT id FROM documents WHERE id=%s FOR UPDATE", (self.a.doc,))
            result = self.db.execute("UPDATE document_versions SET active=false WHERE id=%s",
                                     (previous,))
            self.assertEqual(result.rowcount, 1)
            self.db.execute("UPDATE document_versions SET active=true WHERE id=%s", (pending,))

        self.reject("23514", "ck_document_versions_active_indexed", switch)
        self.assertEqual(self.db.execute(
            "SELECT id FROM document_versions WHERE document_id=%s AND active",
            (self.a.doc,)).fetchall(), [(previous,)])

    def test_concurrent_activation(self):
        self.race(jobs=False)


class Retrieval(DatabaseCase):
    def test_dimensions(self):
        key = self.a.chunk()
        self.assertEqual(self.db.execute(
            "SELECT extensions.vector_dims(embedding) FROM document_chunks WHERE id=%s",
            (key,)).fetchone(), (384,))
        for size in (383, 385):
            message = self.reject("22000", None, self.a.chunk, 1, embedding=vector(size=size))
            self.assertIn(f"expected 384 dimensions, not {size}", message)

    def test_stored_search_and_gin(self):
        hit = self.a.chunk()
        self.a.chunk(1, "Synthetic ocean waves")
        self.assertEqual(self.db.execute("""
            SELECT search=to_tsvector('english',body) FROM document_chunks WHERE id=%s
        """, (hit,)).fetchone(), (True,))
        query = """SELECT id FROM document_chunks
                   WHERE search @@ plainto_tsquery('english','falcons')"""
        self.assertEqual(self.db.execute(query).fetchall(), [(hit,)])
        self.db.execute("SET LOCAL enable_seqscan=off")
        plan = self.db.execute("EXPLAIN (ANALYZE, COSTS OFF) " + query).fetchall()
        self.assertTrue(any("Bitmap Index Scan on ix_document_chunks_search" in line
                            for line, in plan), plan)

    def test_exact_cosine_order(self):
        for pos, embedding in enumerate([vector(0, 1), vector(-1), vector()]):
            self.a.chunk(pos, embedding=embedding)
        rows = self.db.execute("""
            SELECT position, embedding OPERATOR(extensions.<=>) %s::extensions.vector AS distance
            FROM document_chunks WHERE version_id=%s ORDER BY distance
        """, (vector(), self.a.version)).fetchall()
        self.assertEqual(rows, [(2, 0.0), (0, 1.0), (1, 2.0)])


class Jobs(DatabaseCase):
    def job(self, state, attempts=0):
        return self.a.add("ingestion_jobs", version_id=self.a.version, state=state, attempts=attempts)

    def test_duplicate_active(self):
        self.job("running")
        self.reject("23505", "uq_ingestion_jobs_active", self.job, "queued")

    def test_concurrent_insert(self):
        self.race(jobs=True)

    def test_completed_allows_retry(self):
        key = self.job("queued")
        self.db.execute("UPDATE ingestion_jobs SET state='succeeded' WHERE id=%s", (key,))
        self.assertNotEqual(self.job("queued"), key)

    def test_invalid_state(self):
        self.reject("23514", "ck_ingestion_jobs_state", self.job, "lost")

    def test_negative_attempts(self):
        self.reject("23514", "ck_ingestion_jobs_nonnegative_attempts", self.job, "queued", -1)


class Conversations(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.conversation = self.a.add("conversations", owner_id=self.a.member)
        self.message = self.reply()

    def reply(self):
        return self.a.add("messages", conversation_id=self.conversation, role="assistant",
                          body="Synthetic reply", sequence_no=1)

    def cite(self, **kwargs):
        return self.a.add("citations", message_id=self.message, ordinal=1, **kwargs)

    def rate(self, rating):
        return self.a.add("feedback", message_id=self.message, member_id=self.a.member,
                          rating=rating)

    def test_duplicate_sequence(self):
        self.reject("23505", "uq_messages_organization_id_conversation_id_sequence_no", self.reply)

    def test_source_exclusivity(self):
        self.reject("23514", "ck_citations_one_source", self.cite)
        self.reject("23514", "ck_citations_one_source", self.cite, chunk_id=self.a.chunk(),
                    web_url="https://example.invalid/doc")

    def test_web_scheme(self):
        for url in ("http://example.invalid", "file:///test", "javascript:void(0)"):
            self.reject("23514", "ck_citations_https_url", self.cite, web_url=url)
        self.cite(web_url="https://example.invalid/doc")

    def test_invalid_rating(self):
        for rating in (-2, 0, 2):
            self.reject("23514", "ck_feedback_rating", self.rate, rating)

    def test_duplicate_feedback(self):
        self.rate(1)
        self.reject("23505", "uq_feedback_organization_id_message_id_member_id", self.rate, -1)


class Security(DatabaseCase):
    def assert_restricted(self, conn):
        self.assertEqual(conn.execute("""
            SELECT current_user, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole,
                   pg_has_role(current_user, 'dm_test_owner', 'MEMBER'),
                   has_database_privilege(current_database(),'CREATE,TEMP'),
                   has_schema_privilege('documind','USAGE,CREATE')
            FROM pg_roles WHERE rolname=current_user
        """).fetchone(), (RUNTIME,) + (False,) * 7)
        self.assertEqual(conn.execute("""
            SELECT relname FROM pg_class
            WHERE relnamespace='documind'::regnamespace AND relkind='r' AND
            (has_table_privilege(oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
             OR has_any_column_privilege(oid,'SELECT,INSERT,UPDATE,REFERENCES'))
        """).fetchall(), [])

    def test_login_privileges(self):
        verify(self.db, OWNER)
        with connect(RUNTIME) as runtime:
            self.assert_restricted(runtime)
            for query in ("CREATE SCHEMA dm_forbidden", "CREATE TABLE documind.forbidden(i int)",
                          "SELECT * FROM documind.alembic_version",
                          "UPDATE documind.audit_logs SET event='changed'",
                          "DELETE FROM documind.audit_logs"):
                with self.subTest(query=query):
                    self.reject("42501", None, runtime.execute, query, conn=runtime)

    def test_table_denials_with_schema_usage(self):
        with connect(ADMIN) as admin, admin.transaction(force_rollback=True):
            admin.execute("GRANT USAGE ON SCHEMA documind TO documind_runtime")
            admin.execute("SET LOCAL ROLE documind_runtime")
            self.assertEqual(admin.execute("SELECT current_user").fetchone(), (RUNTIME,))
            for query, target in (
                ("SELECT * FROM documind.alembic_version", "table alembic_version"),
                ("UPDATE documind.audit_logs SET event='changed'", "table audit_logs"),
                ("DELETE FROM documind.audit_logs", "table audit_logs"),
                ("CREATE TABLE documind.forbidden(i int)", "schema documind"),
            ):
                reason = self.reject("42501", None, admin.execute, query, conn=admin)
                self.assertIn("permission denied for " + target, reason)
        with connect(RUNTIME) as runtime:
            self.assert_restricted(runtime)

    def test_default_deny_with_grants(self):
        # Uncommitted GRANTs are visible only to this session. Switch the effective
        # role in the same transaction and prove rows exist before the switch.
        with connect(ADMIN) as admin, admin.transaction(force_rollback=True):
            Tenant(admin).populate()
            admin.execute("GRANT USAGE ON SCHEMA documind TO documind_runtime")
            for table in TABLES:
                self.assertTrue(admin.execute(f"SELECT 1 FROM documind.{table}").fetchone())
                admin.execute(f"GRANT SELECT ON documind.{table} TO documind_runtime")
            admin.execute("GRANT INSERT ON documind.organizations TO documind_runtime")
            admin.execute("SET LOCAL ROLE documind_runtime")
            self.assertEqual(admin.execute("""
                SELECT current_user, has_schema_privilege('documind','USAGE'),
                       has_table_privilege('documind.organizations','INSERT')
            """).fetchone(), (RUNTIME, True, True))
            for table in TABLES:
                with self.subTest(table=table):
                    self.assertEqual(admin.execute("""
                        SELECT has_table_privilege(%s,'SELECT'), row_security_active(%s::regclass)
                    """, ("documind." + table,) * 2).fetchone(), (True, True))
                    self.assertEqual(admin.execute(f"SELECT * FROM documind.{table}").fetchall(), [])
            reason = self.reject("42501", None, admin.execute,
                                 "INSERT INTO documind.organizations(slug,name) VALUES ('lab','Lab')",
                                 conn=admin)
            self.assertIn("row-level security", reason)
        with connect(RUNTIME) as runtime:
            self.assert_restricted(runtime)
