# DocuMind database design · Day 1, step 3.3

Design for review, 29 December 2026. No migration has run. The supplied dashboard shows vector 0.8.2 in extensions. Recheck version and schema at connection time.

## System boundaries

- Today, app/db/session.py opens SQLite and app/repositories/audit_repository.py stores raw questions and traces. app/providers/vectorstore.py serves Pinecone. Keep those paths intact during Phase 3. Use synthetic data only.
- Add a separate PostgreSQL module for an opt-in check first. No engine creation at import, startup dependency, writes, dual writes, or silent fallback between stores.
- Target a private documind schema outside the exposed Data API schemas. Use 13 application tables. Supabase manages auth.users and extensions.vector. Keep tickets and evaluation_runs deferred.
- Use synchronous SQLAlchemy 2 and Psycopg 3 for the current sync workflow. Run blocking work outside the async event loop. Use one engine per process, pool_size 3, max_overflow 2, pre_ping enabled. Budget five connections per process plus migrations and background jobs. Verify the project's limits before adding processes.
- Supabase shared session pooler uses port 5432. Use the exact Connect host and user, TLS with hostname verification and a trusted CA. Use a separate direct migration connection when reachable, otherwise a session pooler. Never give the app the migration role. Keep connection strings out of logs and Git.

## Phase 3.4 implementation

The API still uses SQLite for audit and Pinecone for retrieval. No route imports the new dependency. The [manual probe](06-learning-guide.md) is independent of runtime configuration.

- For opt-in access, set DATABASE_URL to a PostgreSQL URL with a login, DNS host and database. Use postgresql+psycopg or postgresql, percent-encode special characters in credentials and omit query options. Set DB_SSL_ROOT_CERT to a trusted local CA file. Missing credentials or CA fail only when PostgreSQL is requested. Both paths enforce verify-full.
- app/db/postgres.py creates one synchronous engine per process on first use. DB_POOL_SIZE (3), DB_MAX_OVERFLOW (2), DB_POOL_TIMEOUT (10 seconds) and DB_POOL_RECYCLE (1800 seconds) control pooling. Checkout uses pre-ping. DB_CONNECT_TIMEOUT defaults to 5 seconds. Each transaction sets a local DB_STATEMENT_TIMEOUT_MS (5000). Only overflow may be zero.
- Use session_scope() for a short unit of work. Successful exit commits, failures roll back and the session closes in either case. FastAPI can use Depends(get_db_session) for database-only operations. For workflows with LLM calls, finish the scope before the call and open a new one afterwards. Call dispose_engine() after sessions close when shutting down a process that opted in.
- SQLAlchemy receives a credential-free engine URL. A connection creator passes the private login directly to Psycopg. SQL echo is disabled and bound parameters are hidden. Never log settings, connection arguments or driver exceptions.

## Request lifecycle after cutover

1. Verify identity and derive profile from the signed subject. Treat the selected organization as an untrusted request until membership is checked.
2. In a short transaction bind identity, check active membership, retrieve only permitted evidence and capture version IDs. Release the connection before calling external services.
3. Before returning or storing an answer, recheck the caller's rights and source versions. Discard the answer if access has changed. Store messages, evidence references and sanitized audit metadata together.
4. Roll back on failure. A new transaction always needs fresh identity context.

## Retrieval choice

Retain normalized MiniLM vectors of dimension 384. Start with exact cosine distance over permitted rows. Add a generated text-search vector and GIN index for lexical search. GIN does not provide BM25. Measure exact hit rate, p95 latency and storage on the real corpus before adding HNSW. Compare approximate recall with exact results under the same permission filters. A second 384-dimensional model can still be incompatible. Partition comparisons by model and revision.

[Relationships](02-er-diagram.md) · [Columns](03-schema-reference.md) · [Authorization](04-security-and-rls.md) · [Rollout](05-migration-strategy.md) · [Lab](06-learning-guide.md)

References: [Supabase connections](https://supabase.com/docs/guides/database/connecting-to-postgres) and [pgvector](https://github.com/pgvector/pgvector).
