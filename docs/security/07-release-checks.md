# Phase 4 release checks and Phase 5 ingestion design

## Deployment gate

1. Run `python -m integration offline`. In the disposable PostgreSQL 17 lab, run
   `python -m integration inspect` and `python -m integration test`. Verify the
   lab was built from the reviewed 0002 migration and independent access matrix.
   Record the reference security digest from that lab. Never learn the expected
   value from the target being checked. Use a matching PostgreSQL version.
2. Set APP_ENV=production and DB_SECURITY_DIGEST to the reviewed value. Pair the
   Supabase Auth project with the runtime pooler username or direct database
   hostname. Keep database credentials server-side. Do not expose documind via
   the Data API. Parameterize queries and never execute user-supplied SQL.
   The backend is trusted to bind identity and approvals. The runtime login can
   set identity variables, so the database cannot authenticate the end user.
3. After a separately approved migration, run `python -m scripts.check_security`
   against the intended target with its migrator login and trusted CA. This
   checks 0002 and compares policy expressions, helper definitions and runtime
   column privileges in a read-only transaction. Runtime has no migration-table
   access. It checks role, ownership and RLS at transaction start and compares
   the digest in production. Public health is liveness only.
4. On staging, verify two unrelated synthetic tenants, a revoked session,
   invalid organization selection and an inactive profile. Repeat on an
   isolated restore before switching traffic. Block release on any mismatch.
5. Use the supplied launchers with access logging disabled. Exclude queries
   and authorization headers at proxies. Configure trusted proxy addresses.
   Each worker accepts 120 authentication attempts per peer and 600 total per
   minute, with eight provider exchanges at once. Enforce shared limits at
   ingress when scaling and set a body deadline there. Alert on sustained
   429/503 responses, audit failures and storage above 80%. Assign a retention
   period and test archival before accepting real data.

## Enrollment and recovery

An operator verifies the organization and target independently. Set
ENROLLMENT_APPROVALS to a JSON array of [organization UUID, profile UUID]
string pairs and restart workers. Remove consumed approvals and restart.
Unapproved pairs return the same 404 without a profile lookup. The database
still checks administrator rights, active profiles and membership history.
The allowlist is enforced by the trusted service, not by direct SQL.

For loss of the last usable administrator, pause writes and record an incident
ID, operator and second approver. Verify the tenant and an active replacement
identity independently. Rehearse on a restore first. Use a temporary operator
limited to that tenant, lock the organization and verify that no usable admin
remains. Insert a new membership for a previously unenrolled identity and an
audit record with incident ID, operator and target in one transaction. Never
reactivate historical rows. Roll back on any mismatch. Remove temporary rights,
verify unrelated memberships are unchanged and repeat tenant checks. This
procedure requires an operator rehearsal before production use.

For credential exposure, pause affected traffic, rotate the affected secrets,
replace deployment values, recycle pools and workers, revoke affected sessions
and confirm old credentials fail. Repeat the deployment gate before reopening.

## Phase 5.1 ingestion boundary

Keep ingestion and chat disabled until this design is implemented and tested.

- Check a current session and active content administrator before reading an
  upload. Stream to private quarantine with byte, type and time limits. Use a
  server-generated object key. Bind the tenant, submitting membership, immutable
  version and pending job atomically. Clean up orphan objects on failure.
- Give a separate worker login only narrow claim, heartbeat, completion and
  failure routines. Never pass user tokens or runtime database credentials.
  Claim one pending job under a bounded lease and verify tenant, version,
  storage key and submitting membership from stored records. Release the
  transaction before parsing or embedding.
- Stage chunks by version and attempt. Reject stale leases, cancel revoked
  jobs and cap transient retries. Recheck authorization and version state
  inside the publication transaction. Publish once or discard staged chunks.
- Test cross-tenant claims, cancellation, stale workers, duplicate delivery
  and revocation during embedding. Retrieval must retain every contributing
  version and chunk, including uncited evidence. Recheck all contributors on
  publication and later reads. Save messages and evidence atomically.
