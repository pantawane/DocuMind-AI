# Migration and rollback checklist

## 3.4 · Connection check only

Use a lazy synchronous SQLAlchemy engine and psycopg 3. Local developer chooses the DB credentials privately. A privileged bootstrap login is only for the isolated diagnostic. Never use it as a runtime default. Distinguish a successful connection from an authorized runtime role.

Use a one-shot NullPool diagnostic, a five-second connection timeout and a short statement timeout. Start an explicit read-only transaction. Check SELECT 1, current_database(), current_user, transaction_read_only, server version and vector's installed version and namespace in pg_extension joined to pg_namespace. Execute a synthetic vector distance check. Roll back and dispose even on error. Do not print the URL, password, raw errors, host or API keys. The probe must not import app.main, open SQLite or contact any AI provider.

## 3.5 · SQLAlchemy models

Create a separate PostgreSQL base and models matching the [schema](03-schema-reference.md). Add the pgvector Python adapter for ORM types. Qualify the vector type and operators using the discovered extension schema. Verify metadata and foreign keys offline. Keep SQLite session helpers and Pinecone paths unchanged.

## 3.6 · Alembic

1. Use a separate migration credential, no fallback to the runtime URL. Check target database and role privately. Set the version table in the application schema after provisioning that schema.
2. Verify vector exists. Stop on mismatched extension schema. Never drop or move shared extensions. Exclude managed schemas from autogeneration and manually review generated SQL.
3. Create organizations and profiles, memberships, documents, versions, chunks, grants, jobs, conversations, messages, citations, audit logs and feedback in dependency order. Add partial indexes, GIN, RLS and least-privilege grants explicitly. Do not call create_all at startup.
4. Test upgrade, downgrade and repeat upgrade on an isolated disposable PostgreSQL database with vector installed. Never run destructive tests on the dashboard's main project. Downgrade only migration-owned objects, in reverse order.

## 3.7 · Acceptance and later cutover

- Verify constraints, invalid vector length rejection, version activation rollback, audit append-only rules and the [access matrix](04-security-and-rls.md) with the actual runtime role. Run offline regression tests without credentials separately.
- Phase 4 handles identity. Phase 5 handles files. Before routing real requests, reindex approved synthetic files, compare counts, source citations, retrieval quality and latency. Record mismatches and require review.
- No automatic data import from SQLite or Pinecone. Never route restricted requests back to an unscoped legacy provider. On failure stop the rollout, keep previous authorized data intact and roll forward or restore a tested backup. No data-bearing downgrade without an explicit recovery plan.

[Alembic tutorial](https://alembic.sqlalchemy.org/en/latest/tutorial.html) · [SQLAlchemy PostgreSQL](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html)
