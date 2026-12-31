# Day 1 · Disposable PostgreSQL acceptance testing

The lab exercises [revision 0001](08-migration-guide.md) and
[0002](../security/05-row-level-security.md) on a
local, disposable server. The signed request tests run FastAPI in process.
No test needs an HTTP listener, existing data, hosted credentials or a deployment.

## Run from Windows Command Prompt

Use the project virtual environment with the packages in `requirements.txt`,
OpenSSL 3 (on PATH or bundled with Git for Windows), Docker CLI, Compose with
`up --wait` and a running local Linux Docker Engine. The launcher uses the
Windows Docker named pipe. No host PostgreSQL installation is needed.

```bat
cd /d "%USERPROFILE%\Downloads\DocuMind-AI"
call .venv\Scripts\activate.bat
docker --host npipe:////./pipe/docker_engine version
set COMPOSE_DISABLE_ENV_FILE=1
docker compose version
python -m pip check
```

For a **fresh** cluster run each command separately. Stop at the first error.
If the cluster is already running, go straight to inspection or tests.

```bat
python -m integration start
python -m integration rehearse
python -m integration test
python -m integration offline
git diff --check
```

- `start` generates disposable credentials, starts the service, waits for its
  TCP health check, verifies TLS, then provisions the roles, schema and extension.
  The first run may download the pinned image. There are no application tables yet.
- `rehearse` runs online Alembic upgrade, current with a head check, and check.
  It then **drops all 13 application tables** via downgrade to base, verifies
  the empty revision table and unchanged extension OID, upgrades again and
  compares the catalog definitions. Rehearsal requires empty application tables.
  It checks 0001 default-deny, rejects an unsafe default function grant,
  upgrades to 0002, downgrades to 0001, verifies denial again and finishes at
  0002 with Alembic head and ORM checks. Run alone on a fresh lab configured
  with the current role names. Do not keep an inspection transaction open.
- `test` is the repeatable integration suite against revision 0002. It performs
  no downgrade. Run it again with `python -m integration test`.
- `security` runs the authentication and authorization subset of `test`.
  Both commands verify the local TLS target, versions, schema, four helper
  signatures and empty application tables before and after the suite.
  Run one lab command at a time. An unexpected row stops the run without
  deleting it. The bootstrap rehearsal needs an empty organization list.
- `offline` uses the existing unittest discovery under `tests` with the settings
  dotenv source disabled. Integration tests live outside discovery.
  Skips, expected failures and incomplete runs produce a nonzero exit status.
  The Phase 4.10 minimum counts are 5 baseline, 39 security, 60 full integration
  and 233 offline. Review these floors when intentionally consolidating tests.

## Phase 4.10 defensive acceptance

For a running lab at the current 0002, use the following in the activated
CMD session. The full run includes every focused test. Count the subset once.

```bat
python -m integration inspect
python -m integration security
python -m integration test
python -m integration offline
python -m pip check
git diff --check
git diff --cached --check
git diff --exit-code HEAD -- tests/test_pilot_guardrails.py
```

* [Signed requests](../../integration/identity.py) exercise real routes, JWT
  verification, service decisions, the runtime pool and committed audit results.
  Disposable P-256 keys stay in memory. Only the JWKS and current-session HTTP
  responses use [HTTPX MockTransport](https://www.python-httpx.org/advanced/transports/).
  The test process disables both application dotenv sources before importing
  routes and blocks nonlocal Python socket connections. Database safety still
  depends on the separate TLS, endpoint, role and cluster checks.
* [Synthetic actors](../../integration/actors.py) include administrators and
  employees in A and B, a KB administrator in A, a disabled membership, an
  inactive profile with an active membership, a nonmember, a new subject and
  one user with KB rights in A and employee rights in B. Each tenant has
  committed data in all 13 tables. Cleanup uses only generated tenant and
  profile IDs.
* [The matrix](../../integration/matrix.py) compares exact IDs from unfiltered
  runtime reads against inserted IDs. Every table has a positive control.
  Empty results, zero affected rows and SQL errors are distinct outcomes.
  Direct privilege and RLS errors require 42501. Profile inserts also check
  the RLS reason. Membership commands assert DM403, DM404 or DMLAD. The
  [operation matrix](../security/05-row-level-security.md) defines what
  these tests permit. Existing tests cover concurrency, source changes,
  inactive accounts, denial audits and transaction boundaries.
* Organization settings have no HTTP command. The test checks the runtime
  UPDATE denial. Uploads return 403 for employees and the specific disabled
  ingestion 503 for authorized admins. Feedback tests check read eligibility
  and forbidden direct writes. No upload, chat, or feedback writer is enabled.
  The lab cannot establish hosted privileges, provider behavior or deployment readiness.

## Inspect the running database

From the same activated CMD session, print the inventory, revision and all
constraint definitions, or open the bundled PostgreSQL client.

```bat
docker --host npipe:////./pipe/docker_engine ps --filter name=documind-acceptance-pg
python -m integration inspect
python -m integration psql
```

The shortcut verifies the container and TLS endpoint, then opens an owner
session over the container's SCRAM-protected Unix socket. Transactions default
to read-only. The owner can bypass RLS. Never use this session to evaluate
runtime visibility. At the **psql prompt**, run the following.

```sql
SHOW transaction_read_only;
SELECT current_database(), current_user, version();
SELECT extversion, extnamespace::regnamespace FROM pg_extension WHERE extname='vector';
SELECT * FROM documind.alembic_version;
\dt documind.*
\d+ documind.document_versions
\d+ documind.document_chunks
\d+ documind.ingestion_jobs
SELECT conrelid::regclass AS child, conname, pg_get_constraintdef(oid)
FROM pg_constraint
WHERE connamespace='documind'::regnamespace
  AND conrelid <> 'documind.alembic_version'::regclass
ORDER BY child, conname;
SELECT relname, relrowsecurity FROM pg_class
WHERE relnamespace='documind'::regnamespace AND relkind='r' ORDER BY relname;
\q
```

For a quick noninteractive check use these directly in CMD.

```bat
echo \dt documind.*|python -m integration psql
echo \d+ documind.document_chunks|python -m integration psql
```

Expect 14 relations in the table listing including revision tracking. The
13 application tables should be empty after a successful run. The regression
suite uses synthetic data. Expect 30 policies at 0002 and none at 0001.

## Isolation and guardrails

- The [Compose service](../../integration/compose.yaml) uses the official
  [pgvector image](https://github.com/pgvector/pgvector#docker),
  `pgvector/pgvector:0.8.2-pg17-bookworm`, pinned by SHA-256 digest.
  Local verification on Linux amd64 returned PostgreSQL 17.10 and vector 0.8.2
  in `extensions`. The version choice matches the extension version recorded
  in the design. Hosted server compatibility remains unverified.
- Project `documind-acceptance`, container `documind-acceptance-pg`, database
  `documind_disposable`, host `127.0.0.1:55437`. One CPU, 512 MiB memory limit,
  32 MiB shared buffers, 16 connections and a 256 MiB data
  [tmpfs](https://docs.docker.com/engine/storage/tmpfs/). Stopping the container
  loses the database. The Docker VM and host Python have separate overhead.
- `python -m integration` launches an interpreter with an allowlist of OS
  variables and [Compose dotenv loading disabled](https://docs.docker.com/compose/how-tos/environment-variables/envvars/#compose_disable_env_file).
  Keep using the launcher. Do not run raw Compose or Alembic commands here.
  No inherited database URLs, application settings or libpq options are needed.
- Each start creates a random cluster ID, three random passwords and a seven-day
  local server certificate with an IP SAN. The signing key is discarded.
  The CA is trusted only by these connections. The ignored `integration/.state`
  directory holds test secrets until cleanup. Keep it private. The application
  Docker build excludes the entire integration directory.
- `dm_test_admin` provisions vector, pre-creates the schema and runs isolated
  grant tests. `dm_test_owner` owns the application schema and runs Alembic.
  `documind_runtime` has CONNECT and vector access before revision 0002.
  Two NOLOGIN roles own the restricted functions. Synthetic API roles
  exercise the grant exclusions. Network
  logins require TLS and SCRAM. Alembic uses the existing migration engine and
  [verify-full](https://www.postgresql.org/docs/17/libpq-ssl.html) with a freshly
  constructed test URL scoped to each command.
- The guard checks client host, port, database, login, session role, SSL mode,
  server TLS, internal port and the disposable cluster ID. The migration guard
  runs on the actual SQLAlchemy transaction. Downgrade locks tables before
  checking emptiness. Cleanup checks Docker labels and identity before removal.

## Acceptance criteria

| Area | What the suite verifies |
|---|---|
| Schema | 13 tables with RLS, 95 columns, 13 PKs, 25 FKs including 13 composite FKs, 20 unique constraints, 19 checks, 15 explicit indexes, 30 policies at head. Revision tracking and constraint-backed indexes are counted separately. |
| Tenant references | Two complete tenant graphs. Substitute the other tenant's valid parent in each of the 13 composite keys. Require SQLSTATE 23503 and the exact FK name. |
| Document lifecycle | Version, digest and status constraints, one active version, failed activation rollback and competing activations. |
| Retrieval | Stored English search vector, matching and nonmatching rows, GIN plan, exact cosine ordering and 384 dimensions. Reject 383 and 385. Sequential scans are disabled locally only for the GIN usability check on tiny fixtures. |
| Ingestion | Active-job uniqueness, concurrent insertion, successful retry after completion, invalid states and negative attempts. |
| Conversations | Message sequence, exactly one citation source, HTTPS, rating values and feedback uniqueness. |
| Security | Effective privileges and denied DDL, version tracking and audit writes. Temporary grants prove read filtering on all 13 populated tables and a denied insert independent of missing privileges. |

[Autogenerate check](https://alembic.sqlalchemy.org/en/latest/autogenerate.html#running-alembic-check-to-test-for-new-upgrade-operations)
compares against the ORM without writing a revision. Catalog snapshots add
column defaults, generated expressions, named constraint definitions, RLS
and index checks. Tests ordinarily roll back. Two concurrency cases commit
unique synthetic parents for independent connections, prove blocking with
[pg_blocking_pids](https://www.postgresql.org/docs/17/functions-info.html),
then clean up only those IDs. A timeout fails the case.

The runtime login is tested directly. Uncommitted grants require one
transaction, so the administrator uses `SET LOCAL ROLE documind_runtime`,
checks effective privileges and [row security](https://www.postgresql.org/docs/17/ddl-rowsecurity.html),
then rolls back. A fresh runtime connection checks that no grants remain.
This demonstrates default-deny at 0001. The 0002 suite uses a separate
runtime connection for visibility, ownership, revocation, vector and lexical
filtering, pooled identity, profile provisioning and membership races.
Owner connections only prepare data, inspect results or simulate concurrent
changes in these authorization cases. Hosted verification remains separate.

## Safe cleanup

Exit psql with `\q`. Run this only when finished inspecting the disposable cluster.

```bat
python -m integration clean
```

This removes the verified container by ID, its empty labelled network and
the generated test files. The image remains cached. No volume pruning or
project-wide removal is needed. For another fresh run, repeat the start,
rehearsal and test commands.

## Troubleshooting

| Symptom | Action |
|---|---|
| Named pipe denied or Engine unavailable | Verify Docker access and Linux container mode with the version command above. |
| Existing state, name conflict or port occupied | Inspect the dedicated name first. Leave unrelated resources alone. Clean only a matching disposable instance. |
| OpenSSL missing | Install OpenSSL 3 or Git for Windows and reopen CMD. |
| TLS verification fails | Check the clock and seven-day certificate lifetime. Clean and recreate the lab. Never disable verification. |
| Cluster stopped or expired | Run guarded cleanup, then start and rehearse again. Restarting a tmpfs container cannot restore its previous database. |
| Wrong cluster ID, unexpected role or labels | Stop. Verify the checkout and container. Do not edit the marker, supply another URL or force removal. |
| Unexpected 0002 helper signatures | An older local build may have the same revision and policy count. Confirm the lab is disposable and empty before guarded cleanup, start and rehearsal. Never patch a deployed migration to match a lab. |
| Migration or lock timeout | Close other test sessions. Use inspect to check revision and tables. Investigate unexpected rows or schema drift before retrying. |
| Interrupted race leaves synthetic rows | Inspect first. Recreate the disposable lab with guarded cleanup when you are ready to discard it. |
| Permission denied with runtime login | Expected before identity policies and least-privilege grants. Do not elevate runtime privileges. |
