# Organization authorization · Day 1 Phase 4.6

This records Phase 4.6. [Phase 4.7](05-row-level-security.md) supersedes the
implementation notes below and moves membership locking into a database routine.

Ready for application review only. Revision `0001` still denies the runtime
role. This step adds no grants, policies, migration, privileged login or public
bootstrap. Never use the owner to make an API request succeed. The existing
public chat, admin-key ingestion, SQLite audit and shared Pinecone pilot remain
outside this authorization boundary. Keep the pilot isolated from tenant traffic.

## Reconciliation

The [schema](../database/03-schema-reference.md) assigns roles and document
grants to memberships. The [database strategy](../database/04-security-and-rls.md)
and [Phase 4 design](01-authentication-authorization-architecture.md) agree on
document and conversation scope. For ambiguous job and audit visibility, use
the narrower Phase 4 rules. Jobs have no requester column. A document's
`uploaded_by` records provenance. It grants no continuing access.

| Action in an active organization | employee | kb_admin | org_admin |
| --- | --- | --- | --- |
| Read an active document | read or write grant | Yes | Yes |
| Submit a version to an active document through future validated ingestion | write grant | Yes | Yes |
| Create or retire a document, manage grants, view jobs | No | Yes | Yes |
| Read tenant audit, manage memberships | No | No | Yes |
| Access an active private conversation | Owner only | Owner only | Owner only |
| Edit profile status or identity | No | No | No |

All other actions default to denial. A permission decision does not enable a
retrieval, ingestion, grant, job or audit endpoint. Updating one's display name
still uses [the self-only profile contract](03-profile-provisioning.md).

## Requests

1. Use one Bearer token with the [existing verifier](02-access-token-verification.md).
   The frozen `AuthenticatedPrincipal` contains only the verified UUID. Never
   accept identity, actor or tenant authority from headers, a body or JWT metadata.
2. Provision through the existing `POST /api/profiles/me` separately. Tenant
   operations never create a profile or enroll a user implicitly.
3. Send exactly one `X-Organization-ID` with a canonical nonzero UUID. In a
   short transaction, bind the subject and untrusted selector with parameterized
   transaction-local `set_config`. Join active profile, organization and own
   membership before accepting the database role. A frozen `OrganizationContext`
   records the result. There is no process-wide membership or grant cache.
4. Resource checks use a single statement and match tenant, membership and
   resource. The [dependencies](../../app/api/authorization.py) include
   `get_active_profile`, `get_current_membership`, `require_permission`,
   `require_document` (path key `document_id`) and `require_owned_conversation`
   (path key `conversation_id`). Use `get_authenticated_principal` for identity
   alone. Tenant queries include the profile check themselves.
5. Dependencies give a point-in-time decision. Never treat a returned context
   as authority for another transaction. Rebind and recheck in the transaction
   that reads or changes protected data. Finish it before external calls. Recheck
   permissions and versions before returning results. All membership changes
   require `require_current_session` before the body and transaction.

| HTTP operation | Accepted input | Success |
| --- | --- | --- |
| GET /api/memberships/me | Selected organization | 200 with own profile, organization, membership IDs and role |
| POST /api/memberships | JSON with existing active `profile_id` and `role` | 201 with membership ID |
| PATCH /api/memberships/{membership_id} | JSON with `role` only | 204 |
| DELETE /api/memberships/{membership_id} | No body | 204 with access removed |

The role in a command describes the target's new role. It never describes the
actor. Mutations reject query parameters and unexpected JSON fields. Use
one `application/json` Content-Type header and UTF-8 JSON up to 4096 bytes.
Duplicate JSON keys are rejected, including escaped equivalents.
Status codes are 401 with Bearer challenge
for missing or invalid authentication, 400 for missing, repeated or malformed
selectors, 403 for inactive or unauthorized tenant access and last-admin denial,
and the same 404 for hidden or missing resources. Duplicate enrollment returns
409. Invalid content size, media type and payload return 413, 415 and 422
respectively. Authentication infrastructure and database failures fail closed.

## Membership invariants

Only a verified active org admin may add an active profile or assign any of
the three roles to another active member. No self-enrollment or self-promotion.
Self-demotion or departure requires another effective admin. Soft removal keeps
foreign keys intact and deletes document grants. The unique organization/profile
pair remains reserved. Re-enrollment and reactivation are intentionally unavailable
until a reviewed workflow addresses private history and old grants.

The [command service](../../app/services/memberships.py) requires PostgreSQL
READ COMMITTED. It checks authority before taking the organization row lock,
then re-reads the actor with FOR SHARE after waiting. Shared profile locks
prevent deactivation while allowing other organizations to check the same
profiles without reciprocal exclusive locks. All commands serialize on the
same organization row. To remove or demote an admin, lock a different active
admin membership with an active profile. Commit the change and a server-identified
audit event together or roll back both. Never base the decision on a cached count.
Direct privileged SQL outside this path is outside the guarantee. Any future
profile deactivation or bulk change must lock all affected organizations in
stable UUID order and preserve this invariant too.

## Controlled first administrator design

1. An authorized operator verifies the approved organization slug, intended
   UUID, confirmed non-anonymous Supabase account UUID and approval record
   through a trusted channel. Do not select by registration order or metadata.
2. Use a separate restricted offline operator session on the verified target.
   Keep its credentials out of the application. In one transaction serialize
   bootstrap attempts, check existing organizations and lock the intended
   profile. Require an empty initial state or a previously recorded exact
   successful bootstrap. On an exact retry verify the same organization,
   profile and active admin membership and perform no writes.
3. Abort on conflicts, an inactive profile, an unrelated existing organization
   or any ambiguous prior state. Insert only a missing approved profile,
   the new organization and its first active org admin. Append an allowlisted
   bootstrap event with an internal request UUID and retain the operator approval
   outside the tenant data. Verify the resulting records before commit.
4. Roll back on any failure. Close the operator session and verify with the
   runtime role after policies are reviewed. Recovery of an existing tenant
   requires separate authorization. No bootstrap endpoint or automatic grant.

## Next phase RLS contract

Keep the private schema and non-owner, non-BYPASSRLS runtime. Preserve `0001`.
Limit column privileges and use operation-specific USING and WITH CHECK
predicates for existing and proposed rows. Missing or empty settings mean no
access. Never grant public execution, schema creation, TRUNCATE or role changes.

- **Profiles** follow the [profile policy proposal](03-profile-provisioning.md).
  Only own insertion and active own display-name changes are allowed.
- **Memberships and organizations** need a nonrecursive active-identity check.
  One option is a private, fixed-query helper with no caller ID arguments
  that reads only the bound subject and selected organization and returns
  their verified active membership ID and role or no row. Use a dedicated
  NOLOGIN owner with minimal column access and separate nonrecursive policies
  limited to that lookup. Qualify objects, fix search_path to trusted schemas,
  revoke PUBLIC execution and allow only intended callers. Never have the
  ordinary memberships policy query itself or depend on an organizations
  policy that queries it back. Expose only the active selected organization
  and actor's own active membership. Discovery needs a separate self-only path.
- **Administration** cannot work under self-only reads alone. Before enabling
  mutations, port the command transaction to a narrowly granted audited routine
  or equivalently constrained administrative path. It must independently enforce
  actor, target, locks, last-admin, grant cleanup and audit rules. Test it under
  the runtime login. Do not grant general membership DML, profile enumeration
  or organization UPDATE just to support row locking. The current ORM commands
  demonstrate the transaction on synthetic fixtures and stay denied under 0001.
- **Documents and document_permissions** require the active chain and matching
  tenant. Read only own grants or admin-scoped grants. Document visibility
  requires an active document and the matrix above. Avoid a document/grant
  policy cycle. Restrict writes to validated operations with immutable tenant
  and server-derived uploader and grantee checks.
- **Document_versions, document_chunks and ingestion_jobs** inherit document
  scope. Filter direct queries and ranking candidates. Retrieval requires
  active indexed versions. Job status is admin-only. Worker writes need a
  separate scoped worker path.
- **Conversations, messages, citations and feedback** require active owner
  membership throughout. Keep owner immutable. Recheck all contributing sources
  before exposing assistant bodies or citations. Require an owned accessible
  assistant message for feedback. Deny direct unverified assistant content.
- **Audit_logs** allow only org-admin reads and controlled append with verified
  tenant and actor. Deny runtime updates and deletion. Durable denial logging
  remains a later phase.

Before release test runtime isolation, pooled connection reuse after commit and
rollback, forged ownership, direct queries, revocation and competing commands.
Keep operations without an implemented safe path denied.

## Verification in Windows CMD

Run each line separately and stop on failure. These checks use the isolated
runner, which disables dotenv and filters the inherited environment.

```bat
cd /d "%USERPROFILE%\Downloads\DocuMind-AI"
call .venv\Scripts\activate.bat
python -m pip check
python -m integration offline
git diff --check
git diff --exit-code HEAD -- tests/test_pilot_guardrails.py
```

For an independent [local lab](../database/09-database-acceptance-testing.md),
use Docker Desktop in Linux container mode and a free loopback port 55546.
Continue in the same activated CMD. The new temporary copy excludes credentials
and existing lab state. Rehearsal drops and recreates empty application tables
only inside the fresh disposable database. Run cleanup only in that copy.

```bat
set "LAB=%TEMP%\documind46-%RANDOM%-%RANDOM%"
python -c "import os,shutil,pathlib; d=pathlib.Path(os.environ['LAB']); d.mkdir(); [shutil.copytree(n,d/n,ignore=shutil.ignore_patterns('.state','.env*','__pycache__')) for n in ('app','integration','migrations')]; shutil.copyfile('alembic.ini',d/'alembic.ini')"
pushd "%LAB%"
python -c "from pathlib import Path; files=[Path('integration')/n for n in ('cluster.py','local.py','compose.yaml')]; [p.write_text(p.read_text('utf8').replace('documind-acceptance',Path.cwd().name).replace('55437','55546'),'utf8') for p in files]"
python -m integration start
python -m integration rehearse
python -m integration test
python -m integration clean
popd
```

The synthetic owner fixture verifies command behavior and actual blocking.
The runtime test verifies denial only. Neither proves positive runtime access.
Cleanup removes lab credentials, the verified container and its network.
The temporary source copy remains.

Further reading includes [FastAPI dependencies](https://fastapi.tiangolo.com/tutorial/dependencies/sub-dependencies/),
[PostgreSQL locks](https://www.postgresql.org/docs/17/explicit-locking.html),
[transaction isolation](https://www.postgresql.org/docs/17/transaction-iso.html)
and [row security](https://www.postgresql.org/docs/17/ddl-rowsecurity.html).
