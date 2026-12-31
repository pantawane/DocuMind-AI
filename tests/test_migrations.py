"""Compile real Alembic SQL offline. Only synthetic driver inputs and mocks."""

from argparse import Namespace
import io
from pathlib import Path
import re
import runpy
import unittest
from unittest.mock import MagicMock, patch

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import MetaData, Table
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.pool import NullPool
from sqlalchemy.schema import CreateIndex, CreateTable

from app.core.config import Settings
from app.db import models
from app.db.base import Base
from app.db.postgres import DatabaseError
from migrations import runtime
from migrations.pg_types import Vector

ROOT = Path(__file__).resolve().parents[1]
INI = ROOT / "alembic.ini"
PREVIEW = ROOT / "docs/database/07-initial-migration-preview.sql"
TABLES = (
    "organizations profiles memberships documents document_versions document_chunks "
    "document_permissions ingestion_jobs conversations messages citations audit_logs feedback"
).split()
DIALECT = pg.dialect()
FAKE = "postgresql+psycopg://owner:fake%40value@unit.invalid:5432/example"


def offline_sql(action, revision):
    output = io.StringIO()
    config = Config(str(INI), output_buffer=output, cmd_opts=Namespace(cmd=(action,)))
    with patch.object(runtime, "migration_engine", side_effect=AssertionError), \
            patch.object(Settings, "__init__", side_effect=AssertionError), \
            patch("psycopg.connect", side_effect=AssertionError):
        action(config, revision, sql=True)
    return output.getvalue()


def definitions(ddl):
    """Compare complete column and constraint DDL regardless of constraint order."""
    return sorted(line.strip().removesuffix(",") for line in ddl.strip().splitlines()[1:-1])


class MigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = offline_sql(command.upgrade, "0001")

    def test_one_root_and_preview_matches(self):
        script = ScriptDirectory.from_config(Config(str(INI)))
        self.assertEqual(script.get_bases(), ["0001"])
        self.assertEqual(script.get_heads(), ["0002"])
        self.assertEqual(script.get_revision("0002").down_revision, "0001")
        self.assertIsNone(script.get_revision("0001").down_revision)
        source = Path(script.get_revision("0001").path).read_text(encoding="utf8")
        self.assertNotRegex(source, r"app\.|create_all|Base\.metadata")
        normalized = "\n".join(line.rstrip() for line in self.sql.splitlines()).rstrip() + "\n"
        self.assertEqual(PREVIEW.read_text(encoding="utf8"), normalized)
        self.assertNotRegex(self.sql, r"(?i)postgres(?:ql)?(?:\+psycopg)?://|password|database_url")
        self.assertNotIn("sqlalchemy.url", INI.read_text(encoding="utf8"))

    def test_bootstrap_and_table_order(self):
        self.assertTrue(self.sql.startswith("BEGIN;"))
        self.assertTrue(self.sql.rstrip().endswith("COMMIT;"))
        ordered = [
            "SET LOCAL statement_timeout = 60000", "SET LOCAL lock_timeout = 5000",
            "SET LOCAL search_path = pg_catalog, pg_temp",
            "pg_catalog.pg_extension", "e.extname = 'vector' AND n.nspname = 'extensions'",
            "CREATE SCHEMA IF NOT EXISTS documind", "CREATE TABLE documind.alembic_version",
            "CREATE TABLE documind.organizations", "INSERT INTO documind.alembic_version",
        ]
        positions = [self.sql.index(item) for item in ordered]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(re.findall(r"CREATE TABLE (\S+)", self.sql),
                         ["documind.alembic_version"] + [f"documind.{n}" for n in TABLES])
        self.assertIn("VALUES ('0001')", self.sql)

    def test_every_column_default_and_named_constraint_matches_metadata(self):
        self.assertEqual(set(Base.metadata.tables), {f"documind.{n}" for n in TABLES})
        ddl = dict(re.findall(r"CREATE TABLE documind\.(\w+) (\(.*?\n\));", self.sql, re.S))
        for name in TABLES:
            with self.subTest(table=name):
                table = Base.metadata.tables[f"documind.{name}"]
                expected = str(CreateTable(table).compile(dialect=DIALECT))
                self.assertEqual(definitions(ddl[name]), definitions(expected))
                for parent in re.findall(r"REFERENCES documind\.(\w+)", ddl[name]):
                    self.assertLess(TABLES.index(parent), TABLES.index(name))
        self.assertEqual(self.sql.count("FOREIGN KEY(organization_id, "), 13)
        self.assertEqual(self.sql.count("ON DELETE RESTRICT"), 25)

    def test_indexes_and_search(self):
        expected = [str(CreateIndex(i).compile(dialect=DIALECT))
                    for t in Base.metadata.tables.values() for i in t.indexes]
        actual = re.findall(r"^(CREATE (?:UNIQUE )?INDEX .*?);$", self.sql, re.M)
        self.assertCountEqual(actual, expected)
        self.assertEqual(len(actual), 15)
        self.assertEqual(self.sql.count("CREATE UNIQUE INDEX "), 2)
        self.assertIn("USING gin (search)", self.sql)
        self.assertIn("embedding extensions.vector(384) NOT NULL", self.sql)
        self.assertIn("search TSVECTOR GENERATED ALWAYS AS "
                      "(to_tsvector('english'::regconfig, body)) STORED", self.sql)

    def test_private_schema_and_deny_by_default(self):
        self.assertEqual(
            re.findall(r"ALTER TABLE documind\.(\w+) ENABLE ROW LEVEL SECURITY;", self.sql),
            TABLES,
        )
        for role in ("PUBLIC", "anon", "authenticated", "service_role"):
            self.assertIn(f"REVOKE ALL ON SCHEMA documind FROM {role};", self.sql)
            revoked = re.search(rf"REVOKE ALL ON TABLE (.+?) FROM {role};", self.sql)
            self.assertCountEqual(revoked[1].split(", "),
                                  [f"documind.{t}" for t in TABLES + ["alembic_version"]])
        self.assertNotRegex(self.sql, r"(?i)\b(GRANT|POLICY|DROP|TRUNCATE|CASCADE|UPDATE)\b|DELETE FROM")
        self.assertNotRegex(self.sql, r"(?i)\b(auth|storage|public|realtime)\.")
        self.assertNotRegex(self.sql, r"(?i)(CREATE|ALTER) (SCHEMA (?!IF NOT EXISTS documind)|EXTENSION)")
        self.assertEqual(self.sql.count("extensions."), 1)

    def test_destructive_downgrade_is_scoped_and_reversed(self):
        sql = offline_sql(command.downgrade, "0001:base")
        self.assertEqual(re.findall(r"DROP [^;]+;", sql),
                         [f"DROP TABLE documind.{name};" for name in reversed(TABLES)])
        self.assertIn("DELETE FROM documind.alembic_version", sql)
        self.assertNotRegex(sql, r"(?i)\bCASCADE\b|ALTER EXTENSION|DROP SCHEMA|CREATE SCHEMA")


class SecurityMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = offline_sql(command.upgrade, "0001:0002")

    def test_incremental_preview_and_chain(self):
        preview = PREVIEW.with_name("10-runtime-security-preview.sql")
        normalized = "\n".join(line.rstrip() for line in self.sql.splitlines()).rstrip() + "\n"
        self.assertEqual(preview.read_text("utf8"), normalized)
        self.assertNotRegex(self.sql, r"(?i)postgres(?:ql)?(?:\+psycopg)?://|password|database_url")
        self.assertNotRegex(self.sql, r"(?i)CREATE TABLE|ALTER TABLE|CREATE ROLE|ALTER ROLE|auth\.uid")
        self.assertIn("SET version_num='0002'", self.sql)
        full = offline_sql(command.upgrade, "head")
        self.assertLess(full.index("VALUES ('0001')"), full.index("CREATE POLICY"))
        self.assertEqual(full.count("CREATE POLICY"), 30)

    def test_helper_membership_requires_set_only(self):
        self.assertIn("OR admin_option OR inherit_option OR NOT set_option", self.sql)
        self.assertIn("roleid = principal.oid AND member = current_user::regrole", self.sql)

    def test_runtime_policy_surface_and_grants(self):
        reads = re.findall(r"CREATE POLICY documind_runtime_select ON documind\.(\w+) FOR SELECT", self.sql)
        self.assertCountEqual(reads, TABLES)
        writes = re.findall(r"CREATE POLICY documind_runtime_(?!select)\w+ ON documind\.(\w+) FOR (\w+)",
                            self.sql)
        self.assertCountEqual(writes, [("profiles", "INSERT"), ("profiles", "UPDATE")])
        self.assertRegex(self.sql, r"FOR UPDATE TO documind_runtime USING \(active .+ WITH CHECK \(active ")
        grants = re.findall(r"^GRANT .*?;$", self.sql, re.M)
        self.assertEqual(len(grants), 13 + 10 + 5 + 1 + 1 + 1 + 4)
        for grant in grants:
            self.assertNotRegex(grant, r"(?i)\b(PUBLIC|anon|authenticated|service_role|TRUNCATE|ALL|alembic_version)\b")
        direct = [g for g in grants if "TO documind_runtime" in g and " ON documind." in g]
        self.assertEqual(len(direct), 14)
        self.assertCountEqual([g for g in grants if g.startswith("GRANT EXECUTE")], [
            "GRANT EXECUTE ON FUNCTION documind.active_actor() TO documind_runtime, documind_commands;",
            "GRANT EXECUTE ON FUNCTION documind.readable_answer(uuid) TO documind_runtime;",
            "GRANT EXECUTE ON FUNCTION documind.record_denial(uuid, uuid, integer) TO documind_runtime;",
            "GRANT EXECUTE ON FUNCTION documind.manage_member(text, uuid, text, uuid) TO documind_runtime;",
        ])
        self.assertEqual([g for g in direct if not g.startswith("GRANT SELECT (")], [
            "GRANT INSERT (id), UPDATE (display_name) ON documind.profiles TO documind_runtime;"
        ])
        self.assertEqual(self.sql.count("SECURITY DEFINER"), 4)
        self.assertEqual(self.sql.count("SET search_path = pg_catalog, pg_temp"), 4)
        self.assertEqual(self.sql.count("REVOKE ALL ON FUNCTION"), 4)
        self.assertNotRegex(self.sql, r"(?i)\bEXECUTE\s+(?:format|'|\$)")

    def test_security_rollback_is_data_preserving(self):
        down = offline_sql(command.downgrade, "0002:0001")
        policies = re.findall(r"CREATE POLICY (\w+ ON documind\.\w+)", self.sql)
        self.assertCountEqual(re.findall(r"DROP POLICY (.+?);", down), policies)
        self.assertEqual(down.count("DROP FUNCTION"), 4)
        self.assertCountEqual(re.findall(r"REVOKE ALL ON TABLE documind\.(\w+)", down), TABLES)
        self.assertIn("REVOKE USAGE ON SCHEMA documind", down)
        self.assertIn("SET version_num='0001'", down)
        self.assertNotRegex(down, r"(?i)DROP TABLE|DROP SCHEMA|CASCADE|DISABLE ROW|DELETE FROM|TRUNCATE")


class MigrationEnvironmentTests(unittest.TestCase):
    def test_filters_and_stable_vector_rendering(self):
        with patch("alembic.context") as context:
            context.is_offline_mode.return_value = True
            runpy.run_path(str(ROOT / "migrations/env.py"))
        opts = context.configure.call_args.kwargs
        self.assertIs(opts["target_metadata"], Base.metadata)
        self.assertTrue(opts["include_schemas"])
        self.assertEqual(opts["version_table_schema"], "documind")
        include = opts["include_name"]
        for schema in (None, "public", "auth", "storage", "extensions", "realtime", "other"):
            self.assertFalse(include(schema, "schema", {}))
            self.assertFalse(include("profiles", "table", {"schema_name": schema}))
        self.assertTrue(include("documind", "schema", {}))
        for name in TABLES + ["other", "alembic_version"]:
            self.assertEqual(include(name, "table", {"schema_name": "documind"}), name in TABLES)
        for schema, name in (("auth", "profiles"), ("documind", "unrelated")):
            table = Table(name, MetaData(), schema=schema)
            self.assertFalse(opts["include_object"](table, name, "table", True, None))
        column = models.DocumentChunk.__table__.c.embedding
        self.assertTrue(opts["include_object"](column, "embedding", "column", False, None))
        autogen = MagicMock()
        self.assertEqual(opts["render_item"]("type", column.type, autogen), "Vector(384)")
        autogen.imports.add.assert_called_once_with("from migrations.pg_types import Vector")
        self.assertEqual(Vector(384).compile(dialect=DIALECT), "extensions.vector(384)")

    def test_no_fallback_or_unsafe_url_or_ca(self):
        with patch.object(runtime, "os") as system, patch("psycopg.connect") as driver, \
                patch.object(Settings, "__init__", side_effect=AssertionError):
            for value, cert in [(None, __file__), ("", __file__), (FAKE, ""),
                                ("bad" + FAKE, __file__), (FAKE + "?sslmode=disable", __file__)]:
                system.environ = {"DATABASE_URL": FAKE, "DB_SSL_ROOT_CERT": cert,
                                  "MIGRATION_DATABASE_URL": value}
                with self.assertRaises(CommandError) as caught:
                    runtime.migration_engine()
                self.assertNotIn("unit.invalid", str(caught.exception))
            driver.assert_not_called()

    def test_single_use_tls_and_safe_driver_failure(self):
        with patch.object(runtime, "os") as system, patch.object(
            Settings, "__init__", side_effect=AssertionError
        ):
            system.environ = {"MIGRATION_DATABASE_URL": FAKE, "DB_SSL_ROOT_CERT": __file__}
            engine = runtime.migration_engine()
        self.addCleanup(engine.dispose)
        self.assertIsInstance(engine.pool, NullPool)
        self.assertTrue(engine.hide_parameters)
        self.assertFalse(engine.echo)
        self.assertNotIn("unit.invalid", repr(engine))
        connection = MagicMock()
        engine.dispatch.begin(connection)
        connection.exec_driver_sql.assert_called_once_with("SET LOCAL statement_timeout = 60000")
        with patch("psycopg.connect", side_effect=RuntimeError(FAKE)) as driver:
            with self.assertRaises(DatabaseError) as caught:
                engine.connect()
        self.assertNotIn("unit.invalid", str(caught.exception))
        options = driver.call_args.kwargs
        self.assertEqual(options["sslmode"], "verify-full")
        self.assertEqual(options["sslrootcert"], str(Path(__file__).resolve()))
        self.assertEqual(options["connect_timeout"], 5)
        self.assertEqual(options["password"], "fake@value")

    def test_preflight_failure_stops_before_versioning_and_disposes(self):
        with patch("alembic.context") as context, patch.object(runtime, "migration_engine") as factory:
            context.is_offline_mode.return_value = False
            context.execute.side_effect = [None, None, RuntimeError(FAKE)]
            with self.assertRaises(CommandError) as caught:
                runpy.run_path(str(ROOT / "migrations/env.py"))
        self.assertNotIn("unit.invalid", str(caught.exception))
        self.assertIn("pg_catalog.pg_extension", context.execute.call_args.args[0])
        context.run_migrations.assert_not_called()
        factory.return_value.dispose.assert_called_once_with()
