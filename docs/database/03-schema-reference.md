# Schema reference

All tables have id UUID primary key (generated UUID except profiles) and created_at timestamptz default now(). Columns are required unless marked ?. Every table except organizations and profiles also has organization_id UUID referencing organizations.id, and UNIQUE (organization_id, id). All intra-tenant references below are UUIDs with composite foreign keys (organization_id, reference) to (organization_id, id). This prevents a valid ID from another tenant being attached by mistake. Use ON DELETE RESTRICT by default. Index child foreign keys with organization_id first when no existing index covers them.

| Table | Additional fields | Constraints and indexes |
|---|---|---|
| organizations | slug text, name text, active boolean true, allow_web boolean false | Unique lowercase slug |
| profiles | display_name text?, active boolean true | Explicit id, future auth.users.id. No passwords or global role |
| memberships | profile_id UUID references profiles.id, role text, active boolean true | Unique (organization_id, profile_id). Roles employee, kb_admin, org_admin. Index profile_id |
| documents | uploaded_by → memberships, filename text, active boolean true | Logical identity persists across versions. Filename is display metadata |
| document_versions | document_id → documents, version_no int, sha256 text, object_key text, bytes bigint, status text, active boolean false, indexed_at timestamptz? | Positive version number, nonnegative bytes, 64 lowercase hex digest. Unique (organization_id, document_id, version_no) and (organization_id, object_key). Partial unique (organization_id, document_id) where active. Active implies indexed |
| document_chunks | version_id → document_versions, position int, body text, page int?, section text?, embedding extensions.vector(384), model text, revision text, search tsvector generated stored | Unique (organization_id, version_id, position). Zero-based position, page >= 1. GIN on search using explicit English configuration. Preserve repeated paragraphs |
| document_permissions | document_id → documents, member_id → memberships, permission text | Unique (organization_id, document_id, member_id). read or write. Revocation removes grant |
| ingestion_jobs | version_id → document_versions, state text, attempts int default 0, error_code text?, updated_at timestamptz | queued, running, succeeded, failed. Nonnegative attempts. One queued/running job per version via partial unique index. Index (state, created_at) |
| conversations | owner_id → memberships, title text?, active boolean true | Index (organization_id, owner_id, created_at) |
| messages | conversation_id → conversations, role text, body text, sequence_no int | user, assistant or system. Unique (organization_id, conversation_id, sequence_no), positive sequence |
| citations | message_id → messages, ordinal int, chunk_id? → document_chunks, web_url text? | Exactly one source, HTTPS for web. Positive ordinal unique per message. Resolve chunk access at read time |
| audit_logs | actor_id? → memberships, request_id UUID, event text, outcome text, duration_ms int?, metadata jsonb default {} | Nonnegative duration. Index (organization_id, created_at) and request_id. Generate internal UUID independently of caller headers. Allowlist metadata |
| feedback | message_id → messages, member_id → memberships, rating smallint, note text? | Rating -1 or 1. Unique (organization_id, message_id, member_id). Only owner rates assistant answers |

## Content lifecycle

Version status starts pending, then indexing, then indexed or failed. Under a document row lock, skip identical active content and reuse identical in-flight work. Index (organization_id, document_id, sha256) for lookup. Never merge independent documents by hash. A deliberate revert can reuse content from an inactive version while preserving history.

Write chunks against an inactive version. After completeness and dimension checks, lock the document, reject stale jobs, deactivate the old version and activate the indexed replacement in one transaction. A failure rolls back the switch. The partial unique constraint enforces at most one active version. A new or failed document may have none.

Soft-delete documents and conversations, revoke access immediately and queue controlled removal of dependent content. Keep audit IDs and sanitized events under an explicit retention policy. No automatic tenant-wide cascade. Recheck citations and redact dependent answer bodies on revocation.

[PostgreSQL constraints](https://www.postgresql.org/docs/current/ddl-constraints.html) · [Partial indexes](https://www.postgresql.org/docs/current/indexes-partial.html)
