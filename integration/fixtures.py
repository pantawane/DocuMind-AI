"""Synthetic relational fixtures and PostgreSQL error assertions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import time
import unittest
from uuid import UUID, uuid4

import psycopg
from psycopg import sql

from .local import OWNER, connect, verify


def vector(x=1, y=0, size=384):
    return str([x, y] + [0] * (size - 2))


def insert(conn, table, **values):
    query = sql.SQL("INSERT INTO documind.{} ({}) VALUES ({}) RETURNING id").format(
        sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, values)),
        sql.SQL(",").join(sql.Placeholder() for _ in values))
    return conn.execute(query, tuple(values.values())).fetchone()[0]


class Tenant:
    def __init__(self, conn):
        self.conn = conn
        self.org = insert(conn, "organizations", slug="lab-" + uuid4().hex, name="Synthetic")
        self.profile = insert(conn, "profiles", id=uuid4())
        self.member = self.add("memberships", profile_id=self.profile, role="employee")
        self.doc = self.add("documents", uploaded_by=self.member, filename="sample.txt")
        self.version = self.new_version(1)

    def add(self, table, **values):
        return insert(self.conn, table, organization_id=self.org, **values)

    def new_version(self, number, **overrides):
        values = dict(document_id=self.doc, version_no=number, object_key=uuid4().hex,
                      sha256="a" * 64, bytes=64, status="indexed")
        return self.add("document_versions", **(values | overrides))

    def chunk(self, position=0, body="Synthetic falcon flights", embedding=None):
        return self.add("document_chunks", version_id=self.version, position=position,
                        body=body, embedding=embedding or vector(), model="synthetic", revision="1")

    def populate(self) -> dict[str, UUID]:
        chunk = self.chunk()
        grant = self.add("document_permissions", document_id=self.doc, member_id=self.member,
                         permission="read")
        job = self.add("ingestion_jobs", version_id=self.version, state="queued")
        conversation = self.add("conversations", owner_id=self.member)
        message = self.add("messages", conversation_id=conversation, sequence_no=1,
                           role="assistant", body="Synthetic response")
        citation = self.add("citations", message_id=message, chunk_id=chunk, ordinal=1)
        rating = self.add("feedback", message_id=message, member_id=self.member, rating=1)
        audit = self.add("audit_logs", actor_id=self.member, event="test", outcome="ok")
        return {
            "organizations": self.org, "profiles": self.profile, "memberships": self.member,
            "documents": self.doc, "document_versions": self.version, "document_chunks": chunk,
            "document_permissions": grant, "ingestion_jobs": job, "conversations": conversation,
            "messages": message, "citations": citation, "feedback": rating, "audit_logs": audit,
        }


def remove_tenants(organizations: list[UUID], profiles: list[UUID]) -> None:
    """Remove only committed lab fixtures, in foreign key order."""
    with connect() as db, db.transaction():
        verify(db, OWNER)
        for table in ("feedback", "citations", "messages", "conversations", "audit_logs",
                      "ingestion_jobs", "document_permissions", "document_chunks",
                      "document_versions", "documents", "memberships"):
            db.execute(f"DELETE FROM documind.{table} WHERE organization_id=ANY(%s)", (organizations,))
        db.execute("DELETE FROM organizations WHERE id=ANY(%s)", (organizations,))
        db.execute("DELETE FROM profiles WHERE id=ANY(%s)", (profiles,))


class DatabaseCase(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.db = self.stack.enter_context(connect())
        self.stack.enter_context(self.db.transaction(force_rollback=True))
        self.a = Tenant(self.db)

    def reject(self, state, name, operation, *args, conn=None, **kwargs):
        with self.assertRaises(psycopg.Error) as caught:
            with (conn or self.db).transaction():
                operation(*args, **kwargs)
        error = caught.exception
        self.assertEqual(error.sqlstate, state, error.diag.message_primary)
        if name:
            self.assertEqual(error.diag.constraint_name, name)
        return error.diag.message_primary

    def race(self, jobs):
        # Both workers must see committed parents. Use a separate tenant for this case.
        with connect() as first, connect() as second:
            with first.transaction():
                tenant = Tenant(first)
                other = tenant.new_version(2)
            try:
                if jobs:
                    write = """INSERT INTO ingestion_jobs (organization_id,version_id,state)
                               VALUES (%s,%s,'queued')"""
                    left = right = (tenant.org, tenant.version)
                    name = "uq_ingestion_jobs_active"
                    count = "SELECT count(*) FROM ingestion_jobs WHERE organization_id=%s"
                else:
                    write = "UPDATE document_versions SET active=true WHERE id=%s"
                    left, right = (tenant.version,), (other,)
                    name = "uq_document_versions_active"
                    count = "SELECT count(*) FROM document_versions WHERE organization_id=%s AND active"
                with ThreadPoolExecutor(max_workers=1) as pool:
                    with first.transaction():
                        self.assertEqual(first.execute(write, left).rowcount, 1)
                        future = pool.submit(second.execute, write, right)
                        # Prove actual overlap, including which backend is blocking which.
                        deadline = time.monotonic() + 6
                        while not first.execute(
                            "SELECT pg_backend_pid()=ANY(pg_blocking_pids(%s))",
                            (second.info.backend_pid,),
                        ).fetchone()[0]:
                            if future.done():
                                future.result()
                                self.fail("Second writer did not block")
                            self.assertLess(time.monotonic(), deadline, "No lock contention")
                            time.sleep(0.02)
                    with self.assertRaises(psycopg.errors.UniqueViolation) as caught:
                        future.result(timeout=15)
                    self.assertEqual(caught.exception.diag.constraint_name, name)
                    self.assertEqual(first.execute(count, (tenant.org,)).fetchone(), (1,))
            finally:
                with first.transaction():
                    verify(first, OWNER)
                    for table in ("ingestion_jobs", "document_versions", "documents", "memberships"):
                        first.execute(f"DELETE FROM {table} WHERE organization_id=%s", (tenant.org,))
                    first.execute("DELETE FROM profiles WHERE id=%s", (tenant.profile,))
                    first.execute("DELETE FROM organizations WHERE id=%s", (tenant.org,))
