# Profile provisioning — minimum database permissions and RLS policies

DocuMind AI · Day 1 Phase 4.5 · 30 December 2026.
The [0002 contract](05-row-level-security.md) supersedes these proposed
policies and requires explicit transaction-local profile scope.

**Defined only, not deployed.** These grants and policies are authored here
for review and must be added by the upcoming RLS migration, never applied
automatically by the application.

## Scope

This covers `documind.profiles` only, as provisioned by
`app/services/profiles.py` and `app/repositories/profile_repository.py`.
No Supabase-managed auth table (`auth.users`, `auth.identities`, …) is read,
written or granted. No triggers are introduced.

## Request and transaction contract

This step retains the existing `/api/profiles/me` routes. The broader
architecture's proposed `GET /api/me` is outside this step. A client calls
POST after sign-in, before any organization selection. GET and PATCH never
create a missing profile. All three operations use the [Phase 4.4 verifier](02-access-token-verification.md).
It completes any signing key retrieval before the synchronous profile service
opens a PostgreSQL transaction. The service accepts an `AuthenticatedPrincipal`
from this dependency. A bare UUID, an identity header or user metadata cannot
select a different profile.

The repository opens a fresh session per operation. It sets
`app.current_profile_id` to the verified subject and
`app.current_organization_id` to an empty string locally for that transaction.
Provisioning inserts only `id` and relies on database defaults. Under
[READ COMMITTED](https://www.postgresql.org/docs/17/transaction-iso.html)
a conflicting insert can wait for a concurrent transaction whose row is
invisible to the original statement. A separate ORM read gets a fresh
snapshot and returns the committed row. A missing row at that point fails
closed with 503. Verify this isolation level before rollout.

## Runtime role grants (`documind_runtime`)

The dedicated login needs CONNECT to the application database. Audit inherited
privileges and role memberships as well as direct grants. Limit the profile
service to these [column privileges](https://www.postgresql.org/docs/17/sql-grant.html).

```sql
REVOKE ALL ON SCHEMA documind FROM PUBLIC;
REVOKE ALL ON TABLE documind.profiles FROM PUBLIC;

GRANT USAGE ON SCHEMA documind TO documind_runtime;
REVOKE ALL ON TABLE documind.profiles FROM documind_runtime;
GRANT SELECT (id, display_name, active, created_at), INSERT (id), UPDATE (display_name)
    ON TABLE documind.profiles TO documind_runtime;
```

No privileges on `memberships`, `organizations` or any other table: the
service does not create organization memberships and assigns no roles. No
`DELETE` privilege: profiles are never deleted by this service. No role
escalation, ownership, `BYPASSRLS` or superuser rights.

## Row-level security policies (to be added by the RLS migration)

RLS is already enabled on `documind.profiles` by migration 0001; no policy
exists yet, which means deny. Add policies keyed on the transaction-local
identity the service binds with `set_config('app.current_profile_id', :uid, true)` (empty or
absent = no identity):

```sql
CREATE POLICY profiles_select_own ON documind.profiles
    FOR SELECT TO documind_runtime
    USING (id = NULLIF(current_setting('app.current_profile_id', true), '')::uuid);

CREATE POLICY profiles_insert_own ON documind.profiles
    FOR INSERT TO documind_runtime
    WITH CHECK (active AND id = NULLIF(current_setting('app.current_profile_id', true), '')::uuid);

CREATE POLICY profiles_update_own ON documind.profiles
    FOR UPDATE TO documind_runtime
    USING (active AND id = NULLIF(current_setting('app.current_profile_id', true), '')::uuid)
    WITH CHECK (active AND id = NULLIF(current_setting('app.current_profile_id', true), '')::uuid);
```

PostgreSQL checks both [SELECT and INSERT policies](https://www.postgresql.org/docs/17/sql-createpolicy.html)
on a proposed row with `ON CONFLICT (id) DO NOTHING`. The proposed row uses
the default active status. An existing inactive row remains unchanged. The
self-read policy deliberately includes it so the backend can deny access.

## Application-layer enforcement (already implemented)

The proposed column grants protect status and identity independently of API
validation. Once authorized to read its own row, the service rejects inactive
profiles with HTTP 403. Only active rows allow name changes.
The backend must bind the verified subject before every protected query.
Never expose the runtime login to clients who could set their own identity.

- `POST /api/profiles/me` takes no body and provisions from the verified JWT subject only.
- `GET /api/profiles/me` takes no body. GET and PATCH return 404 when the profile is missing.
- All three routes reject query parameters. Rejected fields are never echoed in validation errors.
- `PATCH /api/profiles/me` authenticates before reading the body. Send JSON
  with Content-Type application/json (415 for unsupported or missing type).
  The total body limit is 4096 bytes including whitespace (413 if exceeded).
  The request accepts `display_name` only
  (`app/api/schemas.py::ProfileUpdateRequest`, `extra="forbid"`); `id` and
  `active` are predicates only, never assignments. Names may contain up to
  100 printable Unicode characters before trimming, with at least one letter
  or number. Strip surrounding spaces. Render names as untrusted plain text.
- Existing rows — including `active = false` profiles — are never
  reactivated or overwritten by provisioning.
- No passwords, JWTs or refresh tokens are stored; the `profiles` table
  holds only `id`, `display_name`, `active` and `created_at`.

## Deployment notes

- Revision `0001` alone cannot authorize this service. No runtime grants or
  policies are installed by the application. Never substitute the owner login.
- The isolated `python -m integration test` suite uses a synthetic owner
  fixture to test SQL behavior, including a blocked insert and pooled connection
  reuse after commit and rollback. The restricted login must still fail closed.
  See the [local lab guide](../database/09-database-acceptance-testing.md).
- At policy review, test absent and empty context, another user's ID, inactive
  updates, forged inserts, protected column writes and DELETE under the runtime
  role. Confirm that own insertion, conflict reads and name updates succeed
  without membership. Repeat with a reused connection after commit and rollback.
- Review and test these policies against `documind_runtime` (never against
  the migration owner, `anon`, `authenticated` or `service_role`) before
  enabling runtime access.
- Coordinate with the RLS migration that adds policies for the remaining 12
  tables; this document defines only the profile subset.
- Do not execute hosted database migrations automatically; apply through
  the reviewed Alembic migration process with the migration credential.

## Verification in Windows CMD

Run these commands in the checkout. The offline runner isolates the environment
and disables dotenv before importing routes.

```bat
cd /d "%USERPROFILE%\Downloads\DocuMind-AI"
call .venv\Scripts\activate.bat
python -m pip check
python -m integration offline
git diff --check
git diff --exit-code HEAD -- tests/test_pilot_guardrails.py
```

For a running, initialized local lab, use `python -m integration inspect`
followed by `python -m integration test`. If the original lab is stopped, the
following alternative keeps its container and test state intact. Use Docker
Desktop in Linux container mode with port 55547 free. Run each line in the
same CMD session after the offline commands and **stop on any failure**.
The copy contains only application, migration and lab code. It has a fresh
project name, credentials and tmpfs database. The rehearsal drops and
recreates the application tables in that new disposable database.

```bat
set "LAB=%TEMP%\documind45-%RANDOM%-%RANDOM%"
python -c "import os,shutil,pathlib; d=pathlib.Path(os.environ['LAB']); d.mkdir(); [shutil.copytree(n,d/n,ignore=shutil.ignore_patterns('.state','.env','__pycache__')) for n in ('app','integration','migrations')]; shutil.copyfile('alembic.ini',d/'alembic.ini')"
pushd "%LAB%"
python -c "from pathlib import Path; files=[Path('integration')/n for n in ('cluster.py','local.py','compose.yaml')]; [p.write_text(p.read_text('utf8').replace('documind-acceptance',Path.cwd().name).replace('55437','55547'),'utf8') for p in files]"
python -m integration start
python -m integration rehearse
python -m integration test
python -m integration clean
popd
```

Run cleanup only inside the new lab copy. It removes the verified temporary
container, its labelled network and generated test credentials. The copied
source remains in `%LAB%`.
