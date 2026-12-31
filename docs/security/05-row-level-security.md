# Day 1 Phase 4.7 · PostgreSQL security review

## Policy matrix for revision 0002

This matrix reconciles the [Phase 4 design](01-authentication-authorization-architecture.md)
with [the existing commands](04-organization-authorization.md). It describes
`documind_runtime`. A dash means denied. Tenant scope always requires a verified
subject, a selected active organization, an active profile and that profile's
active membership there. Admin means either kb_admin or org_admin in this tenant.
Command means the audited membership and denial routines, with no direct DML grant.
Only the two profile write operations below accept direct runtime writes.

| Table | SELECT | INSERT | UPDATE | DELETE |
|---|---|---|---|---|
| profiles | Self in explicit profile scope (including inactive for rejection), or active tenant self | Own ID only in profile scope, defaults | Active self display_name only in profile scope | — |
| organizations | Selected active organization only | — | — | — |
| memberships | Own active membership only | Command adds another active profile | Command changes role or soft-removes | — |
| documents | Active and admin or own read/write grant | — | — | — |
| document_versions | Visible parent, active and indexed, no storage key | — | — | — |
| document_chunks | Visible version, including direct, lexical and vector reads | — | — | — |
| document_permissions | Own grants or admin in tenant | — | — | Command removes departing member's grants |
| ingestion_jobs | Tenant admin status only | — | — | — |
| conversations | Active and owned by current membership | — | — | — |
| messages | Own visible conversation, user or source-checked assistant only | — | — | — |
| citations | Visible assistant message with every source still permitted | — | — | — |
| feedback | Own rating of visible assistant message | — | — | — |
| audit_logs | Tenant org_admin only | Command appends fixed events | — | — |

The phase authorizes reads for the isolation checks. A document write grant
allows the application to authorize a future submission. No validated
ingestion, worker, chat writer, rating writer, generic audit writer, organization
discovery or bootstrap path is introduced. Even admins cannot inspect someone
else's conversation. Future features need separate review and explicit grants.

## Identity and transaction boundaries

The [JWT verifier](../../app/auth/tokens.py) supplies the principal. Sensitive
membership routes still require the current-session dependency before parsing
the command. Only the verified, nonzero subject becomes the profile ID. The
organization header selects a possible tenant. A JWT role, metadata, caller
request ID, uploader ID or an organization header cannot establish authority.

The pooled [runtime engine](../../app/db/postgres.py) checks the effective
and session login, rejects privileged flags and requires READ COMMITTED. It
shadows all three settings with empty values at transaction start. The two
existing binders use parameterized [transaction-local settings](https://www.postgresql.org/docs/17/functions-admin.html).

* The [profile repository](../../app/repositories/profile_repository.py) binds
  `app.current_profile_id`, an empty `app.current_organization_id` and explicit
  `app.profile_only=1`. This permits onboarding without a membership. An empty
  organization alone never selects that mode. The inactive self row is readable
  here so the service can return 403 without overwriting or reviving the user.
  Self-insert uses defaults and conflict-do-nothing. UPDATE checks both the old
  and new active self row. Only display_name is writable.
* The [tenant scope](../../app/services/authorization.py) binds the two UUIDs
  in a new transaction. The application joins the active chain and PostgreSQL
  independently checks it. Comparing canonical UUID text avoids casting
  malformed settings. Missing, partial, invalid, nil and unrelated identities
  cannot select tenant rows. Roles and grants come from the statement snapshot.
* On normal exit the scope commits. Errors and denials roll back. Sessions
  close in either case. Rebind every time. Tests check the same physical
  session before the next SQLAlchemy begin hook, then test a deliberately
  polluted session through the engine. Never use persistent identity settings.

Direct SQLAlchemy connections do not populate `auth.uid()`. **The backend
is trusted to assert identity.** A stolen runtime credential or arbitrary SQL
execution can forge custom settings and impersonate a member, including an
administrator. Keep credentials server-side, restrict network access, use bound
parameters and prohibit raw SQL endpoints. RLS helps contain omitted filters.
The owner can bypass RLS. Keep it out of application processes. Revalidate
membership and all sources in a fresh transaction after any future external call.
A revocation cannot retract data already returned to a caller.

## Why four security-definer functions

[PostgreSQL policies](https://www.postgresql.org/docs/17/sql-createpolicy.html)
run with the caller's privileges. Ordinary self-only policies would make the
membership and organization checks depend on each other, hide revoked sources
and prevent locking another member during an admin command. Each function
runs as a separate-purpose NOLOGIN role that remains subject to RLS. The
[revision](../../migrations/versions/0002_runtime_security.py) freezes column
lists, revokes PUBLIC execution in the DDL transaction and rejects unexpected
named grants. Functions use fixed queries, schema-qualified application
objects and [a trusted search path](https://www.postgresql.org/docs/17/sql-createfunction.html)
with pg_catalog first and pg_temp last. The denial routine checks the expected membership against the bound identity.

1. [active_actor()](../../migrations/sql/0002_actor.sql) returns zero or one
   membership ID, tenant ID and role. The reader's three root policies
   check settings and active flags directly. Neither they nor the lookup
   consult runtime policies. Only runtime and the command role need execution
   in addition to its owner.
2. [readable_answer(uuid)](../../migrations/sql/0002_answer.sql) accepts a
   message resource ID. It returns false for hidden or missing messages.
   Reader visibility stops at an owned, active conversation. It sees citation
   identifiers for that answer without filtering out lost references. The left
   join to RLS-filtered chunks detects even one inaccessible source. Require
   nonempty contiguous ordinals and allow_web for every web reference. The
   reader cannot select bodies, URLs or embeddings. Runtime citations and
   feedback depend on the resulting visible assistant message. The schema
   cannot prove that a trusted writer recorded every contributing source or
   detect a missing final citation. No interactive message or citation writer
   exists. Verify provenance before importing history or enabling generation.
3. [manage_member](../../migrations/sql/0002_membership.sql) accepts only an
   operation, target resource, requested role and server request UUID. The
   [service](../../app/services/memberships.py) checks authority first. The
   function checks again, serializes on the active organization, then takes
   shared locks on the freshly checked actor membership and profile. Shared
   profile locks block deactivation while permitting concurrent readers in
   other tenants. Target updates lock the selected membership. Losing an admin
   requires another locked, effective admin. Profiles and organizations have
   one UPDATE column privilege solely for locking. Their command UPDATE
   policies use WITH CHECK (false) to prohibit changes. Target roles and active
   status are the only mutable membership columns. A removal deletes grants,
   preserves history and does not permit re-enrollment. Changes and fixed audit
   events succeed or roll back together. The audit check matches the bound
   subject to its historical membership even after self-removal. There is no
   general event or arbitrary metadata input. Only runtime may call the answer
   and command routines besides their respective owners.

4. [record_denial](../../migrations/sql/0002_denial.sql) records only authorization
   denials. After rollback, the API binds the verified profile and tenant in a
   fresh transaction. The function derives both row IDs from active_actor()
   and checks the expected membership. Invalid or stale context, or a failed
   write, leaves a sanitized application alert. Log retention depends on the
   deployment. Authentication failures and unverified tenants use logs only.

The document read path goes from an active member's grants or admin role to
an active document, its active indexed version and its chunks. There is no
reverse grant-to-document dependency. RLS applies to direct reads and to
candidates for both search methods. The application still needs model and
revision filters for future ranking. Job status is admin-only because no
requester column exists. Workers will need an independently reviewed identity,
scoped authorization and grants. The shared pilot stores remain unsuitable
for tenant traffic. No pilot route has been converted here.

## Administrator-only prerequisites

This is a review checklist for an authorized operator. **No hosted execution
is part of this step.** The migration creates no roles and requires no
superuser, role administration or ownership of managed extensions.

1. Verify the private schema, its 13 RLS tables at 0001, version table and
   dedicated migration owner. Keep documind outside all exposed Data API
   schemas. Inspect existing ACLs, default grants, role memberships and
   exposed wrappers. Stop on unexpected objects or grants. Keep anon,
   authenticated, service_role and PUBLIC out of the schema. Before any
   rollout verify that the provider supports these restrictions.
2. Provision the separate LOGIN documind_runtime with CONNECT, no role
   memberships, ownership, replication, superuser, BYPASSRLS, CREATEROLE,
   CREATEDB, database CREATE/TEMP or CREATE on any schema. Use a trusted
   default search path. Account for PUBLIC defaults. PostgreSQL has no
   per-role denial overriding a PUBLIC grant. Do not revoke shared service
   privileges blindly. Stop for administrator review if isolation is infeasible.
3. Provide runtime USAGE on extensions and extensions.vector for the qualified
   cosine operator, with no extension ownership or creation rights. Verify
   operator execution and review other functions exposed through extensions.
   The migrator cannot grant privileges on managed objects it does not own.
4. Provision documind_reader and documind_commands as unprivileged NOLOGIN
   roles with the same restrictions. Give only the trusted migration owner
   SET access to the two helper roles, with inheritance and admin option off.
   The [lab bootstrap](../../integration/local.py) shows PostgreSQL 17 syntax
   using dm_test_owner in place of documind_migrator. The migrator needs
   SQL and PL/pgSQL language usage. [Ownership transfer](https://www.postgresql.org/docs/17/sql-alterfunction.html)
   needs temporary schema CREATE for the new owners. Revision 0002 grants
   it inside the transaction and revokes it before commit.
5. Verify effective permissions separately. Hosted default grants, server
   version, role-management restrictions, pooler identity, query plans and
   production-scale performance have not been tested. Never use a privileged
   login as a fallback. Keep the four versioned SQL files with the revision.

## Offline review and local verification

Compare the [incremental SQL preview](../database/10-runtime-security-preview.sql)
with the [0001 preview](../database/07-initial-migration-preview.sql). The SQL
is for inspection only. The preview strips trailing whitespace. Downgrading
0002 removes policies, helpers and schema/table access while keeping rows,
RLS and administrator-provisioned roles and vector access. The separate
0001 downgrade to base deletes all application tables. Only the guarded lab
performs it and only when all tables are empty.

Use Windows CMD with Docker Desktop running in Linux container mode. Stop at
the first error. For a fresh [disposable lab](../database/09-database-acceptance-testing.md)
run the following. Omit start for an already verified current lab. The
launcher filters the environment and disables dotenv. Use no hosted URLs.

```bat
cd /d "%USERPROFILE%\Downloads\DocuMind-AI"
call .venv\Scripts\activate.bat
python -m pip check
python -m alembic heads
python -m alembic history
python -m alembic upgrade 0001:0002 --sql
python -m alembic downgrade 0002:0001 --sql
python -m integration offline
python -m integration start
python -m integration rehearse
python -m integration test
python -m integration inspect
git diff --check
git diff --exit-code HEAD -- tests/test_pilot_guardrails.py
python -m integration clean
```

The rehearsal checks the original five denial tests at 0001, including after
rollback. The head suite exercises actual runtime logins, blocked concurrent
commands, atomic audit failure, inaccessible citations, dual membership and
pooled connection reuse. See also [Alembic offline mode](https://alembic.sqlalchemy.org/en/latest/offline.html),
[SQLAlchemy pooling](https://docs.sqlalchemy.org/en/20/core/pooling.html) and
[PostgreSQL row security](https://www.postgresql.org/docs/17/ddl-rowsecurity.html).
