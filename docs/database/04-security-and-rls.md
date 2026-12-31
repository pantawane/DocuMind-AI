# Authorization and tenant isolation

## Roles and grants

- A dedicated migration role owns application objects. Scope grants and Alembic reflection to documind. No migration privileges on auth, storage, realtime or extensions. A project administrator enables vector once.
- The runtime login has no superuser, BYPASSRLS, ownership, role escalation or DDL rights. Grant only required schema usage and table operations. Revoke anonymous and PUBLIC access. Keep the private schema outside Data API exposure. A Supabase API key cannot substitute for a database login.
- Enable row-level security on every application table before granting runtime access. Use separate USING and WITH CHECK rules. No matching policy means deny. Do not test access with the owner or the SQL Editor's privileged role.

## Transaction contract

The backend authenticates the JWT in Phase 4. For every transaction, bind app.current_profile_id and app.current_organization_id with parameterized set_config calls and is_local=true. Treat absent or empty settings as no identity. Never accept membership role from a client. These settings are trusted backend assertions. Do not give database credentials or arbitrary SQL execution to clients.

Check profile and organization status and active membership for all tenant reads and writes. Avoid policies that recursively select from memberships. Use a self-only membership lookup policy based on bound IDs and a separate, audited administrative path for member management. Do not permit members to promote themselves. Until Auth is ready use synthetic principals in isolated tests only.

| Data | Read | Write |
|---|---|---|
| Profile, organization, membership | Own profile, selected active organization and own membership only | Trusted provisioning or restricted admin path |
| Documents, versions and chunks | KB and org admins within tenant, or explicit read/write grant for an active member. Retrieval additionally requires active document and active indexed version | KB and org admins manage documents. A write grant permits a new version only via validated ingestion |
| Permissions and jobs | Own grants, authorized job status, or tenant KB/org admins | KB/org admins manage grants. Restricted worker handles processing |
| Conversations, messages, citations, feedback | Active owner only. Recheck each cited source and suppress answers that lost access | Owner actions only. Backend creates assistant messages and citations. Validate rating ownership |
| Audit | Authorized tenant admin only | Allowlisted append-only events. No runtime update/delete/truncate. Never persist raw prompts, credentials or excerpts |

A version or chunk inherits document authorization even if queried directly. Apply the same conditions to lexical and vector candidates before ranking. Do not infer document access merely from organization ownership. Denied and nonexistent sources should be indistinguishable to unauthorized users.

## Required negative tests

Use two organizations, a dual member with different roles, a second employee and one restricted document. Test missing context, cross-tenant references, revoked membership, revoked document grant, private conversation reads by another admin, direct chunk access, denied audit mutation and forged insert ownership. Reuse the same pooled connection after both commit and rollback. No identity may survive either boundary.

[PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html) · [Transaction-local settings](https://www.postgresql.org/docs/current/functions-admin.html)
