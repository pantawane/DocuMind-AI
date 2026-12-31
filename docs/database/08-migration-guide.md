# DocuMind PostgreSQL migrations

This is the historical 0001 guide. The current head is 0002. Review its
[policy matrix and administrator prerequisites](../security/05-row-level-security.md)
and use the [disposable test launcher](09-database-acceptance-testing.md).

**Day 1, Phase 3.6 · Offline preparation only.** Revision `0001` has a [reviewable SQL preview](07-initial-migration-preview.sql). Rendering it does not check a server, privileges, execution plans or enforcement. The application continues to use SQLite and Pinecone.

## How it works

- `alembic.ini` locates the migration tree relative to the repository. There is no connection string in the configuration.
- `migrations/env.py` imports all mappers and uses `Base.metadata` for comparisons. Name filters limit reflection to mapped tables in `documind`. Object filters exclude unrelated metadata. Alembic tracks the revision in `documind.alembic_version`.
- Offline mode compiles PostgreSQL DDL without a login. Online mode uses synchronous SQLAlchemy 2 and Psycopg 3 via the existing connection factory with `NullPool`. A trusted CA and hostname verification are required. Connection timeout is 5 seconds, statement timeout 60 seconds and lock timeout 5 seconds. Driver failures are sanitized. Keep SQL echo and driver tracing disabled.
- PostgreSQL runs the preflight, version management, schema changes and access restrictions in one transaction. The local search path contains only `pg_catalog, pg_temp`. Preflight checks vector installation in `extensions` and rejects privileged or API roles. On initial upgrade it provisions a missing schema before version tracking. It rejects an existing schema owned by another role. It never moves or creates the extension.
- `0001_initial_schema.py` contains frozen Alembic operations. Keep `migrations/pg_types.py` compatible with past revisions. Its vector type renders the qualified name and supports reflection on the migration engine. The generated search column uses the explicit English configuration. The ORM's `ingestion_jobs.updated_at` on-update expression is client-side. The database provides only its insert default.
- The revision enables RLS on every application table and creates no policies or grants. It revokes direct schema and table privileges from PUBLIC and, when present, anon, authenticated and service_role. Table revocations include the version table. Inherited grants still require an administrator's review. Owners normally bypass RLS. See [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html) and the [authorization plan](04-security-and-rls.md).

## Revision 0001 inventory

Each application table has a UUID primary key and a time-zone-aware creation timestamp. Profile IDs are supplied by the caller. All foreign keys use ON DELETE RESTRICT. The composite column counts the tenant-scoped subset of foreign keys. Index counts exclude indexes created implicitly by primary and unique constraints.

| Table | Columns | PK | Unique | Checks | FK | Composite | Explicit indexes |
|---|---:|---:|---:|---:|---:|---:|---:|
| organizations | 6 | 1 | 1 | 1 | 0 | 0 | 0 |
| profiles | 4 | 1 | 0 | 0 | 0 | 0 | 0 |
| memberships | 6 | 1 | 2 | 1 | 2 | 0 | 1 |
| documents | 6 | 1 | 1 | 0 | 2 | 1 | 1 |
| document_versions | 11 | 1 | 3 | 5 | 2 | 1 | 2 |
| document_chunks | 12 | 1 | 2 | 2 | 2 | 1 | 1 |
| document_permissions | 6 | 1 | 2 | 1 | 3 | 2 | 1 |
| ingestion_jobs | 8 | 1 | 1 | 2 | 2 | 1 | 3 |
| conversations | 6 | 1 | 1 | 0 | 2 | 1 | 1 |
| messages | 7 | 1 | 2 | 2 | 2 | 1 | 0 |
| citations | 7 | 1 | 2 | 3 | 3 | 2 | 1 |
| audit_logs | 9 | 1 | 1 | 1 | 2 | 1 | 3 |
| feedback | 7 | 1 | 2 | 1 | 3 | 2 | 1 |
| **Total** | **95** | **13** | **20** | **19** | **25** | **13** | **15** |

The 15 indexes include a GIN index on chunk search and two partial unique indexes. At most one active version may exist per document and one queued or running job per version. The version table adds one column and one primary key separately. See the [schema reference](03-schema-reference.md) for field semantics.

## Offline review in Windows CMD

Run from the checkout using the project's existing virtual environment. No environment secrets are required.

```bat
cd /d "%USERPROFILE%\Downloads\DocuMind-AI"
call .venv\Scripts\activate.bat
python -m pip check
python -m alembic heads
python -m alembic history
python -m alembic upgrade 0001 --sql
python -m alembic downgrade 0001:base --sql
python -m unittest discover -s tests -p test_migrations.py -v
```

Expect one head, `0002`, and review the pinned baseline `0001` separately. Check schema provisioning before the version table, qualified references, defaults, constraint names, partial predicates, GIN and 13 RLS statements. The upgrade must contain no destructive DDL, policy creation or access grants. The preview strips trailing whitespace. The tests compare it with fresh Alembic output and compare compiled column, constraint and index definitions with ORM metadata. Never apply both the preview and the Alembic upgrade. See [Alembic offline mode](https://alembic.sqlalchemy.org/en/latest/offline.html).

## Administrator setup for a future rehearsal

Use a separate disposable PostgreSQL database with synthetic data. Verify the project, database and role privately. Arrange a backup and test recovery before any later data-bearing rollout. Run one migrator at a time.

1. Have an administrator independently provision a dedicated login such as `documind_migrator`. It needs CONNECT, permission to run PL/pgSQL blocks, usage of the existing vector schema and type, and ownership of the private schema and application objects. Give it no superuser, BYPASSRLS, role administration, managed-object ownership or privileged role memberships. Use a trusted default search path such as `pg_catalog`. Keep `documind` out of the login's default search path for unambiguous reflection.
2. Check the existing vector installation with the query below. The previously reported version was 0.8.2. Review any difference. The automated gate checks presence and namespace, without pinning a server version. If missing or misplaced, stop for administrator review. No migration changes a managed schema.
3. Prefer pre-provisioning the schema so the migration role needs no database-wide CREATE privilege. On a **new** database only, an authorized administrator can run the following after verifying the role exists. Substitute the actual dedicated role identifier. If the schema already exists, inspect its owner, ACLs and contents first. Never replace or adopt an unexpected schema.

```sql
CREATE SCHEMA documind AUTHORIZATION documind_migrator;
REVOKE ALL ON SCHEMA documind FROM PUBLIC;
```

Alternatively, the first upgrade can create a missing schema if the migration role already has CREATE on that database. Subsequent runs check ownership. See [CREATE SCHEMA](https://www.postgresql.org/docs/current/sql-createschema.html) and [schema privileges and search paths](https://www.postgresql.org/docs/current/ddl-schemas.html).

4. Inspect role memberships, default privileges and schema grants. Keep `documind` out of the project's exposed Data API schemas. Do not add API grants or expose functions that bypass this boundary. Review dashboard configuration independently of SQL.
5. Provision a distinct runtime login with no ownership, DDL, superuser, BYPASSRLS, role administration or membership in the migration role. **No application grants in this phase.** After identity policies and negative tests are ready, grant only needed schema and type usage and per-table operations. Exclude version tracking, TRUNCATE and administrative rights. Audit writers should only insert approved metadata. Validate actual effective privileges with that login.

## Online execution for a later authorized rehearsal

Use a fresh migration-only CMD process. Inject `MIGRATION_DATABASE_URL` through the secret manager into that process only. Set `DB_SSL_ROOT_CERT` to the absolute path of a trusted local CA file. Use a direct DNS endpoint or session pooler, a PostgreSQL or PostgreSQL+Psycopg URL with a complete login and database, percent-encoded credentials and no query options. Never echo the URL or paste it into a command, log, Git file or application environment. Alembic ignores dotenv and never uses `DATABASE_URL`. See [PostgreSQL TLS verification](https://www.postgresql.org/docs/current/libpq-ssl.html).

Before running DDL, check the intended target using an approved private SQL client under the migration role. Confirm the expected database and role locally. Keep the results private.

```sql
SELECT current_database(), current_user, current_schema();
SELECT e.extversion, n.nspname
FROM pg_catalog.pg_extension e
JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
WHERE e.extname = 'vector';
SELECT pg_catalog.pg_get_userbyid(nspowner) AS owner, nspacl
FROM pg_catalog.pg_namespace WHERE nspname = 'documind';
SELECT relname, relkind FROM pg_catalog.pg_class
WHERE relnamespace = pg_catalog.to_regnamespace('documind');
```

On a fresh target expect no application objects. Stop if objects exist without the expected revision history. After the offline review, run these commands individually in the activated environment. Stop on any error. Pinning the reviewed revision avoids including future changes.

```bat
python -m alembic heads
python -m alembic upgrade 0001
python -m alembic current
```

Stop at 0001 for the historical checks below. Only 0002 should pass the head check. Close the migration shell after verification to discard its environment.

## Verify the result on the disposable target

Expect one version row with `0001`, 13 application tables with RLS enabled and no policies. Check ACLs including inherited privileges separately. For constraint counts, PostgreSQL versions can catalog NOT NULL separately, so filter by type.

```sql
SELECT version_num FROM documind.alembic_version;
SELECT relname, relrowsecurity, relacl
FROM pg_catalog.pg_class
WHERE relnamespace = 'documind'::regnamespace AND relkind = 'r'
  AND relname <> 'alembic_version' ORDER BY relname;
SELECT tablename, policyname FROM pg_catalog.pg_policies WHERE schemaname = 'documind';

SELECT c.contype, count(*), count(*) FILTER (
    WHERE c.contype = 'f' AND cardinality(c.conkey) = 2
) AS composite_fk
FROM pg_catalog.pg_constraint c
WHERE c.connamespace = 'documind'::regnamespace
  AND c.conrelid <> 'documind.alembic_version'::regclass
  AND c.contype IN ('p','u','c','f') GROUP BY c.contype;

SELECT i.indexname, i.indexdef
FROM pg_catalog.pg_indexes i
WHERE i.schemaname = 'documind' AND i.tablename <> 'alembic_version'
  AND NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_constraint c
    WHERE c.conindid = format('%I.%I', i.schemaname, i.indexname)::regclass
      AND c.contype IN ('p','u')
  ) ORDER BY i.indexname;

SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
       a.attgenerated, pg_catalog.pg_get_expr(d.adbin, d.adrelid) AS expression
FROM pg_catalog.pg_attribute a
LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
WHERE a.attrelid = 'documind.document_chunks'::regclass
  AND a.attname IN ('embedding','search');
```

Expect 15 explicit indexes, a 384-dimensional vector and a stored search expression (`attgenerated = 's'`). Follow up with actual invalid-write and runtime-role tests from the [rollout checklist](05-migration-strategy.md). Offline comparisons cannot establish these outcomes.

## Destructive rollback on disposable targets only

Downgrading to base **deletes every row in all 13 application tables**. Review the offline downgrade first. Confirm the isolated target and revision `0001`. Never run this procedure on shared or data-bearing systems. For those systems, halt rollout and use a reviewed forward repair or tested backup restoration.

```bat
python -m alembic current
python -m alembic downgrade base
python -m alembic current
python -m alembic upgrade 0001
python -m alembic current
```

At base the version table should be empty. Inspect the catalog before re-upgrading. Dropping the 13 tables in reverse order removes their local indexes and constraints. The schema, tightened schema ACLs, version table and vector extension remain. External dependencies should block a drop. Investigate rather than forcing it.

## Revision management and troubleshooting

Keep applied revisions and their helper types immutable. Use `python -m alembic revision -m "short description"` for a blank successor. Only use `revision --autogenerate` against a disposable database already at the current head. Review both directions, especially check constraints, renames, server defaults, generated expressions, policies and grants. Removed models are deliberately excluded from reflection, so author intentional drops explicitly. Preserve a single head. Update head-level comparison tests for new revisions and keep a separate baseline preview for `0001`. See [Alembic autogeneration and limitations](https://alembic.sqlalchemy.org/en/latest/autogenerate.html).

| Symptom | Safe next step |
|---|---|
| Missing or rejected configuration | Verify process injection, driver, percent encoding, DNS host, port, database and readable CA path privately. |
| TLS or login failure | Confirm endpoint, login format, certificate chain and hostname. Keep verify-full enabled. |
| Migration failed during preflight | Check vector namespace, migration role flags, schema owner and privileges using the queries above. |
| Lock or statement timeout | Stop competing migrators and investigate blocking sessions or long DDL before retrying. |
| Existing relation or unknown revision | Compare catalog, backups and revision history. Avoid blind stamping or schema deletion. |
| Empty results or access denied | Expected for the unprivileged runtime until grants and identity policies are reviewed. Never switch the app to the owner. |
