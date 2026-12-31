"""Offline metadata and PostgreSQL DDL checks. No database enforces these here."""

import unittest
import warnings

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import CheckConstraint, UniqueConstraint
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.exc import SAWarning
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

from app.db.base import Base

with warnings.catch_warnings():
    warnings.simplefilter("error", SAWarning)
    from app.db import models

    configure_mappers()


DIALECT = pg.dialect()
TABLES = {table.name: table for table in Base.metadata.tables.values()}
GLOBAL = {"organizations", "profiles"}

# Additional columns, with the same nullable marker as the schema reference.
FIELDS = {
    "organizations": "slug name active allow_web",
    "profiles": "display_name? active",
    "memberships": "profile_id role active",
    "documents": "uploaded_by filename active",
    "document_versions": "document_id version_no sha256 object_key bytes status active indexed_at?",
    "document_chunks": "version_id position body page? section? embedding model revision search",
    "document_permissions": "document_id member_id permission",
    "ingestion_jobs": "version_id state attempts error_code? updated_at",
    "conversations": "owner_id title? active",
    "messages": "conversation_id role body sequence_no",
    "citations": "message_id ordinal chunk_id? web_url?",
    "audit_logs": "actor_id? request_id event outcome duration_ms? metadata",
    "feedback": "message_id member_id rating note?",
}

PARENTS = {
    "documents": {"uploaded_by": "memberships"},
    "document_versions": {"document_id": "documents"},
    "document_chunks": {"version_id": "document_versions"},
    "document_permissions": {"document_id": "documents", "member_id": "memberships"},
    "ingestion_jobs": {"version_id": "document_versions"},
    "conversations": {"owner_id": "memberships"},
    "messages": {"conversation_id": "conversations"},
    "citations": {"message_id": "messages", "chunk_id": "document_chunks"},
    "audit_logs": {"actor_id": "memberships"},
    "feedback": {"message_id": "messages", "member_id": "memberships"},
}


def table_ddl(name):
    return str(CreateTable(TABLES[name]).compile(dialect=DIALECT))


class SchemaTests(unittest.TestCase):
    def test_inventory_and_columns(self):
        self.assertEqual(len(Base.metadata.tables), 13)
        self.assertEqual(set(TABLES), set(FIELDS))
        self.assertEqual({m.local_table for m in Base.registry.mappers}, set(TABLES.values()))
        for name, table in TABLES.items():
            with self.subTest(table=name):
                self.assertEqual(table.schema, "documind")
                self.assertEqual(table.primary_key.columns.keys(), ["id"])
                expected = {"id": False, "created_at": False}
                if name not in GLOBAL:
                    expected["organization_id"] = False
                for field in FIELDS[name].split():
                    expected[field.rstrip("?")] = field.endswith("?")
                self.assertEqual({c.name: c.nullable for c in table.c}, expected)
                self.assertIsInstance(table.c.id.type, pg.UUID)
                self.assertTrue(table.c.created_at.type.timezone)
                self.assertIn("created_at TIMESTAMP WITH TIME ZONE DEFAULT now()", table_ddl(name))
                if name == "profiles":
                    self.assertIsNone(table.c.id.server_default)
                    self.assertIsNone(table.c.id.default)
                else:
                    self.assertIn("id UUID DEFAULT gen_random_uuid()", table_ddl(name))

    def test_foreign_keys_and_targets(self):
        for name, table in TABLES.items():
            with self.subTest(table=name):
                expected = {
                    (("organization_id", column), parent, ("organization_id", "id"))
                    for column, parent in PARENTS.get(name, {}).items()
                }
                if name not in GLOBAL:
                    expected.add((("organization_id",), "organizations", ("id",)))
                if name == "memberships":
                    expected.add((("profile_id",), "profiles", ("id",)))
                actual = set()
                for fk in table.foreign_key_constraints:
                    self.assertEqual(fk.ondelete, "RESTRICT")
                    self.assertIs(fk.referred_table, TABLES[fk.referred_table.name])
                    for edge in fk.elements:
                        self.assertIsInstance(edge.parent.type, pg.UUID)
                        self.assertIs(edge.column.table, fk.referred_table)
                    actual.add((tuple(fk.column_keys), fk.referred_table.name,
                                tuple(edge.column.name for edge in fk.elements)))
                self.assertEqual(actual, expected)
                self.assertEqual(len(table.foreign_key_constraints), len(expected))

    def test_tenant_relationships_never_synchronize_organization_id(self):
        for mapper in Base.registry.mappers:
            name = mapper.local_table.name
            if name not in PARENTS:
                continue
            targets = {}
            for rel in mapper.relationships:
                self.assertEqual(rel.lazy, "select")
                self.assertEqual(len(rel.synchronize_pairs), 1)
                remote, local = rel.synchronize_pairs[0]
                self.assertEqual(remote.name, "id")
                targets[local.name] = remote.table.name
                self.assertEqual(
                    {(a.name, b.name) for a, b in rel.local_remote_pairs},
                    {("organization_id", "organization_id"), (local.name, "id")},
                )
            self.assertEqual(targets, PARENTS[name])

    def test_unique_keys_allow_repeated_chunk_bodies(self):
        expected = {
            (name, "organization_id id") for name in TABLES if name not in GLOBAL
        }
        expected.update({
            ("organizations", "slug"),
            ("memberships", "organization_id profile_id"),
            ("document_versions", "organization_id document_id version_no"),
            ("document_versions", "organization_id object_key"),
            ("document_chunks", "organization_id version_id position"),
            ("document_permissions", "organization_id document_id member_id"),
            ("messages", "organization_id conversation_id sequence_no"),
            ("citations", "organization_id message_id ordinal"),
            ("feedback", "organization_id message_id member_id"),
        })
        self.assertEqual({
            (name, " ".join(c.columns.keys()))
            for name, table in TABLES.items()
            for c in table.constraints if isinstance(c, UniqueConstraint)
        }, expected)

    def test_check_constraints(self):
        expected = {
            "organizations": {"slug = lower(slug)"},
            "memberships": {"role IN ('employee', 'kb_admin', 'org_admin')"},
            "document_versions": {
                "version_no > 0", "bytes >= 0", "sha256 ~ '^[0-9a-f]{64}$'",
                "status IN ('pending', 'indexing', 'indexed', 'failed')",
                "NOT active OR status = 'indexed'",
            },
            "document_chunks": {"position >= 0", "page >= 1"},
            "document_permissions": {"permission IN ('read', 'write')"},
            "ingestion_jobs": {
                "state IN ('queued', 'running', 'succeeded', 'failed')", "attempts >= 0",
            },
            "messages": {"role IN ('user', 'assistant', 'system')", "sequence_no > 0"},
            "citations": {
                "ordinal > 0", "(chunk_id IS NULL) <> (web_url IS NULL)",
                "web_url ~* '^https://[^/?#[:space:]]+[^[:space:]]*$'",
            },
            "audit_logs": {"duration_ms >= 0"},
            "feedback": {"rating IN (-1, 1)"},
        }
        for name, table in TABLES.items():
            checks = {str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint)}
            self.assertEqual(checks, expected.get(name, set()), name)
            for check in checks:
                self.assertIn(f"CHECK ({check})", table_ddl(name))

    def test_postgresql_indexes_and_names(self):
        ordinary, partial = set(), set()
        names = set()
        for table in Base.metadata.sorted_tables:
            self.assertIn(f"CREATE TABLE documind.{table.name}", table_ddl(table.name))
            for item in table.constraints | table.indexes:
                self.assertTrue(item.name)
                self.assertNotIn(item.name, names)
                names.add(item.name)
            for index in table.indexes:
                ddl = str(CreateIndex(index).compile(dialect=DIALECT))
                self.assertIn(f" ON documind.{table.name} ", ddl)
                self.assertNotIn("hnsw", ddl.lower())
                if index.unique:
                    self.assertTrue(ddl.startswith("CREATE UNIQUE INDEX "))
                    partial.add(ddl.split(" ON documind.")[1])
                else:
                    self.assertNotIn(" WHERE ", ddl)
                    ordinary.add((table.name, " ".join(index.columns.keys())))
        self.assertEqual(partial, {
            "document_versions (organization_id, document_id) WHERE active",
            "ingestion_jobs (organization_id, version_id) WHERE state IN ('queued', 'running')",
        })
        self.assertEqual(ordinary, {
            ("memberships", "profile_id"),
            ("documents", "organization_id uploaded_by"),
            ("document_versions", "organization_id document_id sha256"),
            ("document_chunks", "search"),
            ("document_permissions", "organization_id member_id"),
            ("ingestion_jobs", "organization_id version_id"),
            ("ingestion_jobs", "state created_at"),
            ("conversations", "organization_id owner_id created_at"),
            ("citations", "organization_id chunk_id"),
            ("audit_logs", "organization_id actor_id"),
            ("audit_logs", "organization_id created_at"),
            ("audit_logs", "request_id"),
            ("feedback", "organization_id member_id"),
        })

    def test_vector_and_generated_english_search(self):
        chunks = TABLES["document_chunks"]
        self.assertIsInstance(chunks.c.embedding.type, VECTOR)
        self.assertEqual(chunks.c.embedding.type.dim, 384)
        ddl = table_ddl("document_chunks")
        self.assertIn("embedding extensions.vector(384) NOT NULL", ddl)
        self.assertIsInstance(chunks.c.search.type, pg.TSVECTOR)
        self.assertTrue(chunks.c.search.computed.persisted)
        self.assertIn(
            "search TSVECTOR GENERATED ALWAYS AS (to_tsvector('english'::regconfig, body)) STORED",
            ddl,
        )
        index, = chunks.indexes
        self.assertIn("USING gin (search)", str(CreateIndex(index).compile(dialect=DIALECT)))

    def test_audit_metadata_and_defaults(self):
        audit = TABLES["audit_logs"]
        self.assertIs(models.AuditLog.metadata, Base.metadata)
        self.assertIs(models.AuditLog.metadata_.property.columns[0], audit.c.metadata)
        self.assertIsInstance(audit.c.metadata.type, pg.JSONB)
        self.assertIn("metadata JSONB DEFAULT '{}'::jsonb", table_ddl("audit_logs"))
        self.assertIn("request_id UUID DEFAULT gen_random_uuid()", table_ddl("audit_logs"))
        self.assertIn("attempts INTEGER DEFAULT 0", table_ddl("ingestion_jobs"))
        self.assertIn("allow_web BOOLEAN DEFAULT false", table_ddl("organizations"))
        for name, table in TABLES.items():
            if "active" in table.c:
                default = "false" if name == "document_versions" else "true"
                self.assertIn(f"active BOOLEAN DEFAULT {default}", table_ddl(name))
