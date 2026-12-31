# DocuMind AI authentication and tenant authorization

Phase 4.1.1 · 30 December 2026 · Design for implementation

This document supersedes the initial Phase 4.1 proposal. It describes planned behavior. Revision `0001` and the current API remain unchanged. The existing chat route is public, ingestion accepts an admin key, and the pilot stores questions in SQLite and uses a shared Pinecone namespace. Keep these routes away from tenant traffic until the controls below pass testing.

## Implementation order and correction checklist

| Phase | Correction | Evidence required before release |
| --- | --- | --- |
| 4.2–4.4 | C2 · Verify Supabase access tokens | Confirm project signing algorithm, configure trusted issuer and audience, test key rotation and invalid tokens offline. |
| 4.5 | C4 · Provision profiles independently | Concurrent first requests create one profile. Disabled users remain disabled. A user without memberships can complete onboarding. |
| 4.6 | C3 · Bind identity before membership lookup | Show tenant isolation and fresh authorization in each transaction, including after connection reuse. |
| 4.7 | C1 · Apply default-deny RLS | Test as the runtime login before and after the new policies and grants. |
| 4.7–4.8 | C5 · Align policies with the schema | Review all 13 tables, rehearse restricted bootstrap, and test role and grant changes. |
| 4.9 | C7 · Isolate legacy routes | Verify protected HTTP responses and zero calls to pilot stores, providers or file writers. |
| 4.10 | C6 · Separate security logs from tenant audit | Verify internal UUIDs, redaction, durable denial events and append-only privileges. |
| 4.11–4.13 | C8 · Preserve migration coverage | Run offline tests, rehearse on disposable PostgreSQL, review results and only then deploy and verify. |

Build these changes in isolation. Include tests with each step. Keep production tenant traffic disabled throughout integration.

## Identity and onboarding

Supabase Auth owns registration, email confirmation, password recovery, login, refresh and sign-out. The client sends an access token as a Bearer credential. FastAPI dependencies authenticate once per request. Use one verifier with PyJWT and its cryptography extra, plus the existing HTTPX dependency. Do not add a second authentication middleware, runtime service-role key, admin key fallback or authentication bypass switch.

1. Derive the issuer and JWKS endpoint from the trusted project URL. Pin the verified asymmetric algorithm for this project. If the project still signs with a shared secret, pause the JWKS rollout until an asymmetric signing plan is approved. Never follow URLs or choose algorithms supplied by a token.
2. Require a known key ID, matching key type and signature, exact issuer, authenticated audience, valid expiration and UUID subject. Validate time constraints when present. Accept only authenticated user access tokens. Reject anonymous sessions, including tokens with the authenticated audience but anonymous identity. Require a verified non-anonymous indication under the project's claim contract. Never derive application roles from metadata.
3. Bound fetch time, response size, cached key count and lifetime. Coalesce refreshes and rate-limit unknown-key refreshes across key IDs. Retry key selection once after refresh. Reject invalid credentials with 401. Fail closed with 503 when verification infrastructure is unavailable and no valid cached key can be used. Never accept stale keys indefinitely. Sign-out alone does not guarantee immediate invalidation of an issued token.
4. Bind the verified subject as the profile ID. On first authenticated access, insert only that ID using a self-only insert policy and restricted column privileges. Use database defaults. Make concurrent inserts idempotent and re-read the row. Never overwrite an existing profile, reactivate it or assign a role. Deny inactive profiles. Commit onboarding independently of tenant selection so a subsequent membership denial cannot undo it.
5. For the first administrator, an authorized operator verifies a confirmed Supabase user UUID, then provisions the organization, profile and first active org-admin membership in one audited offline transaction. Check existing state and abort on conflicts. Keep privileged credentials outside FastAPI. No public bootstrap endpoint, extra bootstrap token or automatic promotion.

## Request and transaction sequence

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI
    participant P as PostgreSQL
    participant L as Model provider
    C->>A: Bearer token and optional organization selector
    A->>A: Verify token and generate request UUID
    A->>P: Begin, bind subject, provision or read own profile
    P-->>A: Commit active profile or deny
    alt Profile or organization discovery
        A->>P: Bind subject in a fresh transaction and read own scope
        P-->>A: Commit and return profile or active organizations
    else Tenant operation
        A->>P: Begin and bind subject and requested organization
        A->>P: Check active profile, organization and own membership
        P-->>A: Return membership and role or deny
        A->>P: Check action and resource permissions under RLS
        P-->>A: Commit permitted read or roll back denial
        opt Future authorized generation after retrieval passes testing
            A->>L: Send only permitted context outside transaction
            L-->>A: Candidate answer
            A->>P: Begin, rebind and recheck membership and all sources
            P-->>A: Commit authorized result or discard it
        end
    end
    A-->>C: Authorized response or sanitized failure
```

Each denial ends the operation immediately. Use short scopes from [postgres.py](../../app/db/postgres.py). Bind `app.current_profile_id` and, for tenant work, `app.current_organization_id` using parameterized transaction-local settings before protected lookups. Missing or empty values yield no tenant access. Reject malformed selectors before binding. Never reuse an ORM session or cached role as proof of authorization across transactions.

The single `X-Organization-ID` UUID is an untrusted selector. Authorize it through the caller's own active membership. Derive membership ID and role from database rows. A selected organization alone confers no access. These settings trust the backend, so clients must never receive database credentials or arbitrary SQL access.

Keep the membership lookup nonrecursive. Its base predicate checks the bound profile, selected organization and active membership. Check active profile and organization through independent predicates. Where checking organization visibility would create a policy cycle, use a narrowly scoped internal lookup that verifies all three active records without recursing. For discovery, expose only the caller's active organization IDs and names through a separate self-only lookup. Never broaden ordinary tenant reads when the selector is absent. Restrict any privileged helper to fixed, schema-qualified queries, a safe search path, minimum owner privileges and explicit execution grants. Revoke public execution.

## HTTP contract during Phase 4

| Route | Authorization and result |
| --- | --- |
| GET /api/health | Public service status only. |
| GET /api/me | Verified user and active own profile. No membership required. |
| GET /api/organizations | Active own profile. Return only active memberships in active organizations, including an empty list for new users. |
| POST /api/chat | Active tenant membership, then 503 until permission-aware retrieval is ready. |
| POST /api/ingest | Active KB or organization administrator, then 503 until safe ingestion is ready. |

Return 401 for missing or invalid credentials, 400 for a missing or malformed required selector, 403 for inactive or unauthorized tenant access, and indistinguishable 404 responses for missing and inaccessible documents. Gate unavailable operations before any upload persistence, indexing, model call, web search or legacy audit write. Remove the production pilot startup dependency on SQLite. Keep pilot helpers isolated for existing tests. Do not use anonymous fallback or generate partial answers.

## Role and permission matrix

Every tenant action requires an active profile, organization and membership in the selected organization. A role applies only in that organization.

| Action | employee | kb_admin | org_admin |
| --- | --- | --- | --- |
| Read active documents | Explicit read or write grant | All in tenant | All in tenant |
| Submit a version of an existing document | Write grant through future validated version flow | Validated ingestion | Validated ingestion |
| Create or retire documents and manage grants | No | Yes | Yes |
| Inspect job status | No requester field available | Tenant jobs | Tenant jobs |
| Access conversations, messages and feedback | Own only | Own only | Own only |
| Manage memberships | No | No | Restricted audited path |
| Read tenant audit | No | No | Yes |

A write grant does not confer general upload, grant administration or direct table modification. Deny self-promotion and changes that remove the last active organization administrator. Serialize competing last-admin changes. Worker processing requires a separate restricted login and verified job scope. An application name or client-supplied flag cannot establish worker authority.

## Database policy matrix

Preserve [revision 0001](../../migrations/versions/0001_initial_schema.py). RLS with no applicable policy denies ordinary row access even when table privileges exist. Owners and bypass roles can escape RLS. Use the non-owner runtime login without superuser, BYPASSRLS, DDL or migration-role membership. Keep the schema private. In revision 0002 grant only operations required by enabled features. Keep future operations denied until their controlled paths exist.

Apply tenant checks to both existing rows and proposed writes. Use operation-specific policies, including USING for existing rows and WITH CHECK for new row values. Prevent reassignment of tenant, owner and actor fields. Restrict writable columns separately. Avoid broad permissive policies that can override narrower checks. Deny unlisted operations, including TRUNCATE. Profile onboarding and self-only discovery are the only pre-selection user paths.

| Table | Permitted visibility | Permitted mutation or restricted path |
| --- | --- | --- |
| `profiles` | Own id only, including status for the activation check. | Self-only initial insert. No runtime status changes. |
| `organizations` | Active organizations.id matching selected ID and active membership. Separate self-only discovery. | Offline bootstrap or restricted administration only. |
| `memberships` | Own active profile_id and selected organization_id through base lookup. | Audited org-admin management only. No unrestricted runtime writes. |
| `documents` | Active document with read or write grant for current member, or either tenant admin role. | Admin-managed creation and retirement. Bind uploaded_by to the authorized membership. |
| `document_versions` | Authorized parent document. Retrieval requires active and indexed version. | Validated version submission and restricted worker transitions only. |
| `document_chunks` | Same authorized document and active indexed version, including direct queries. | Scoped worker only. |
| `document_permissions` | Own member_id grants or either tenant admin role. | Both admin roles may manage grants for same-tenant documents and members. |
| `ingestion_jobs` | Tenant admins only. The schema has version_id and no requester field. | Validated enqueue path and scoped worker state transitions only. |
| `conversations` | Active conversation with owner_id equal to current membership. | Owner only, with immutable ownership. |
| `messages` | Authorized parent conversation. Suppress assistant bodies when source access is lost. | Owner submits user messages only. Trusted backend creates assistant messages. |
| `citations` | Owned message and currently permitted chunk or allowed web source. | Trusted backend validates parent and source before inserting. |
| `feedback` | Own member_id and accessible message in own conversation. | Own rating on an accessible assistant message only. |
| `audit_logs` | Selected tenant's org_admin only. | Controlled append with verified actor and tenant. No runtime update, delete or truncate. |

Filter lexical and vector candidates before ranking. Recheck every contributing source before returning a generated or historical answer. A filtered citation list cannot prove all sources remain accessible. Keep complete provenance and use a restricted read path that checks it without exposing hidden sources or creating message–citation policy recursion. Deny direct access to unverified assistant bodies. Suppress answers with missing or inaccessible provenance. Respect organization allow_web for web sources and never forward private content through fallback search.

## Audit and failure handling

Generate an internal UUID at request entry. Do not use a caller's X-Request-ID as the audit identifier. Log authentication failures and unknown tenant contexts as sanitized application events. Never attribute a failed request to a tenant selected only by a header.

For verified tenant activity, bind organization_id and actor_id from trusted records. Reserve null actors for controlled system events. Allowlist event, outcome, duration and metadata. Commit successful security changes and their audit records together. After a denial rolls back, use a separate short audit transaction with revalidated context. If that fails or the context is no longer valid, emit a sanitized operational alert and preserve the denial. Exclude credentials, tokens, prompts, document excerpts, traces and raw provider errors from security logs.

## Verification and release gates

1. Keep the nine pilot guardrail tests unchanged. Update HTTP tests that previously assumed anonymous chat. Mock providers and test missing claims, wrong issuer or audience, invalid signatures, anonymous users, expiry, key rotation, refresh storms and outages.
2. In [migration tests](../../tests/test_migrations.py), render 0001 explicitly for its original no-grant and no-policy assertions. Test 0002 separately, including its parent, single head, exact privileges, policies and downgrade. Record measured results without assuming a historical test count.
3. Rehearse upgrade, downgrade to 0001 and re-upgrade on disposable PostgreSQL with pgvector. Run the [tenant isolation tests](../database/04-security-and-rls.md) as the runtime login. Include a dual member with different roles, inactive organizations, revoked grants during generation, forged ownership, direct chunk reads, hidden historical answers, cross-user feedback, denied audit mutation and connection reuse after commit and rollback.
4. Confirm first-admin bootstrap is idempotent and cannot promote an unrelated account. Verify failed authorization creates no business writes and preserves the denial event. Review generated SQL and effective grants before any production migration. Verify revision and runtime access after deployment.

## Open checks for Phase 4.2

- Confirm the current signing algorithm, issuer, audience, anonymous-session claim behavior and public key availability. Do not rotate keys during inspection.
- Verify email provider, confirmation, recovery redirects and anonymous sign-in settings. Use exact production callback URLs once handlers exist. The default Supabase email service is limited to team recipients and currently two messages per hour. Validate custom SMTP before external onboarding.
- No additional hosted session store is required. Confirm external email delivery costs separately before public signup.

References include [PostgreSQL 17 row security](https://www.postgresql.org/docs/17/ddl-rowsecurity.html), [Supabase JWT verification](https://supabase.com/docs/guides/auth/jwts), [anonymous sessions](https://supabase.com/docs/guides/auth/anonymous-auth) and [SMTP limits](https://supabase.com/docs/guides/auth/auth-smtp).
