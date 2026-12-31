"""Private tenant access, restricted membership commands and source checks."""

from pathlib import Path

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SQL = Path(__file__).resolve().parents[1] / "sql"
USER = "documind_runtime"
READER = "documind_reader"
COMMAND = "documind_commands"
BOTH = f"{USER}, {READER}"
ROLES = f"{BOTH}, {COMMAND}"

# Freeze column lists so future columns do not silently become readable.
READS = {
    "profiles": "id, display_name, active, created_at",
    "organizations": "id, name, active, allow_web",
    "memberships": "id, organization_id, profile_id, active, role",
    "documents": "id, organization_id, active, filename",
    "document_permissions": "id, organization_id, document_id, member_id, permission",
    "document_versions": "id, organization_id, document_id, version_no, active, status",
    "document_chunks": "id, organization_id, version_id, position, body, page, section, "
                       "embedding, model, revision, search",
    "ingestion_jobs": "id, organization_id, version_id, state, updated_at",
    "conversations": "id, organization_id, owner_id, active, title",
    "messages": "id, organization_id, conversation_id, role, body, sequence_no",
    "citations": "id, organization_id, message_id, ordinal, chunk_id, web_url",
    "feedback": "id, organization_id, message_id, member_id, rating, note",
    "audit_logs": "id, organization_id, actor_id, request_id, event, outcome, duration_ms, "
                  "metadata, created_at",
}
READER_READS = {
    "profiles": "id, active",
    "organizations": "id, active, allow_web",
    "memberships": READS["memberships"],
    "documents": "id, organization_id, active",
    "document_permissions": "organization_id, document_id, member_id, permission",
    "document_versions": "id, organization_id, document_id, active, status",
    "document_chunks": "id, organization_id, version_id",
    "conversations": "id, organization_id, owner_id, active",
    "messages": "id, organization_id, conversation_id, role",
    "citations": "organization_id, message_id, ordinal, chunk_id",
}
# Row locking requires an UPDATE privilege. The lock-only policies reject writes.
COMMAND_GRANTS = {
    "profiles": "SELECT (id, active), UPDATE (active)",
    "organizations": "SELECT (id, active), UPDATE (active)",
    "memberships": f"SELECT ({READS['memberships']}), INSERT (organization_id, profile_id, role), "
                   "UPDATE (role, active)",
    "document_permissions": "SELECT (organization_id, member_id), DELETE",
    "audit_logs": "INSERT (organization_id, actor_id, request_id, event, outcome, duration_ms, metadata)",
}
FUNCTIONS = (
    ("actor", "active_actor()", READER, f"{USER}, {COMMAND}"),
    ("answer", "readable_answer(uuid)", READER, USER),
    ("denial", "record_denial(uuid, uuid, integer)", COMMAND, USER),
    ("membership", "manage_member(text, uuid, text, uuid)", COMMAND, USER),
)

# Comparing canonical UUID text avoids exceptions on invalid or empty settings.
SUBJECT = "pg_catalog.current_setting('app.current_profile_id', true)"
ORG = "pg_catalog.current_setting('app.current_organization_id', true)"
ZERO = "'00000000-0000-0000-0000-000000000000'"
SELF = f"id::text = {SUBJECT} AND id <> {ZERO}"
PROFILE = f"{SELF} AND {ORG} = '' AND pg_catalog.current_setting('app.profile_only', true) = '1'"
SELECTED = f"organization_id::text = {ORG} AND organization_id <> {ZERO}"
ACTOR = "documind.active_actor()"
TENANT = f"organization_id = (SELECT tenant_id FROM {ACTOR})"
MEMBER = f"(SELECT member_id FROM {ACTOR})"
ADMIN = f"(SELECT member_role FROM {ACTOR}) IN ('kb_admin', 'org_admin')"
OWN_CHAT = """EXISTS (SELECT FROM documind.conversations AS c
    WHERE (c.organization_id, c.id) = (messages.organization_id, messages.conversation_id))"""


def visible(table: str, roles: str, predicate: str) -> tuple[str, str, str]:
    return table, roles, f"SELECT USING ({predicate})"


# Each (table, role list, operation) appears exactly once. Reader policies on
# the three root tables never call active_actor, breaking the dependency cycle.
POLICIES = (
    visible("profiles", READER, f"active AND {SELF}"),
    visible("organizations", READER, f"active AND id::text = {ORG} AND id <> {ZERO}"),
    visible("memberships", READER, f"active AND {SELECTED} AND profile_id::text = {SUBJECT}"),
    visible("profiles", USER, f"({PROFILE}) OR (active AND {SELF} AND EXISTS (SELECT FROM {ACTOR}))"),
    ("profiles", USER, f"INSERT WITH CHECK (active AND {PROFILE})"),
    ("profiles", USER, f"UPDATE USING (active AND {PROFILE}) WITH CHECK (active AND {PROFILE})"),
    visible("organizations", USER, f"active AND id = (SELECT tenant_id FROM {ACTOR})"),
    visible("memberships", USER, f"active AND {TENANT} AND id = {MEMBER}"),
    visible("document_permissions", BOTH, f"{TENANT} AND (member_id = {MEMBER} OR {ADMIN})"),
    visible("documents", BOTH, f"""active AND {TENANT} AND ({ADMIN} OR EXISTS (
        SELECT FROM documind.document_permissions AS g
        WHERE (g.organization_id, g.document_id) = (documents.organization_id, documents.id)
          AND g.member_id = {MEMBER} AND g.permission IN ('read','write')))"""),
    visible("document_versions", BOTH, """active AND status = 'indexed' AND EXISTS (
        SELECT FROM documind.documents AS d
        WHERE (d.organization_id, d.id) = (document_versions.organization_id, document_versions.document_id))"""),
    visible("document_chunks", BOTH, """EXISTS (SELECT FROM documind.document_versions AS v
        WHERE (v.organization_id, v.id) = (document_chunks.organization_id, document_chunks.version_id))"""),
    visible("ingestion_jobs", USER, f"{TENANT} AND {ADMIN}"),
    visible("conversations", BOTH, f"active AND {TENANT} AND owner_id = {MEMBER}"),
    visible("messages", READER, f"role = 'assistant' AND {OWN_CHAT}"),
    # The reader can see all citations of an owned answer, including revoked
    # sources. Its separate messages policy terminates at the conversation.
    visible("citations", READER, """EXISTS (SELECT FROM documind.messages AS m
        WHERE (m.organization_id, m.id) = (citations.organization_id, citations.message_id))"""),
    visible("messages", USER, f"""{OWN_CHAT} AND (role = 'user' OR
        (role = 'assistant' AND documind.readable_answer(id)))"""),
    visible("citations", USER, """EXISTS (SELECT FROM documind.messages AS m
        WHERE (m.organization_id, m.id) = (citations.organization_id, citations.message_id)
          AND m.role = 'assistant')"""),
    visible("feedback", USER, f"""member_id = {MEMBER} AND EXISTS (
        SELECT FROM documind.messages AS m
        WHERE (m.organization_id, m.id) = (feedback.organization_id, feedback.message_id)
          AND m.role = 'assistant')"""),
    visible("audit_logs", USER, f"{TENANT} AND (SELECT member_role FROM {ACTOR}) = 'org_admin'"),
    visible("profiles", COMMAND, "active"),
    ("profiles", COMMAND, "UPDATE USING (active) WITH CHECK (false)"),
    visible("organizations", COMMAND, f"active AND id::text = {ORG}"),
    ("organizations", COMMAND, f"UPDATE USING (active AND id::text = {ORG}) WITH CHECK (false)"),
    visible("memberships", COMMAND, SELECTED),
    ("memberships", COMMAND, f"INSERT WITH CHECK ({SELECTED} AND active AND profile_id::text <> {SUBJECT})"),
    ("memberships", COMMAND, f"UPDATE USING ({SELECTED} AND active) WITH CHECK ({SELECTED})"),
    visible("document_permissions", COMMAND, SELECTED),
    ("document_permissions", COMMAND, f"DELETE USING ({SELECTED})"),
    ("audit_logs", COMMAND, f"""INSERT WITH CHECK ({SELECTED} AND ((event = 'authorization.denied' AND outcome = 'denied'
          AND actor_id = {MEMBER}) OR (outcome = 'success'
        AND event IN ('membership.added','membership.removed','membership.role_changed')))
        AND EXISTS (SELECT FROM documind.memberships AS m
          WHERE (m.organization_id, m.id) = (audit_logs.organization_id, audit_logs.actor_id)
            AND m.profile_id::text = {SUBJECT}))"""),
)


def upgrade() -> None:
    op.execute((SQL / "0002_preflight.sql").read_text("utf8"))
    op.execute(f"GRANT USAGE ON SCHEMA documind TO {ROLES}")
    for role, columns in ((USER, READS), (READER, READER_READS)):
        for table, fields in columns.items():
            op.execute(f"GRANT SELECT ({fields}) ON documind.{table} TO {role}")
    op.execute(f"GRANT INSERT (id), UPDATE (display_name) ON documind.profiles TO {USER}")
    for table, rights in COMMAND_GRANTS.items():
        op.execute(f"GRANT {rights} ON documind.{table} TO {COMMAND}")

    # Transfer function ownership inside the DDL transaction. No committed
    # CREATE privilege, PUBLIC execution window or migration-owner definer.
    op.execute(f"GRANT CREATE ON SCHEMA documind TO {READER}, {COMMAND}")
    for file, signature, owner, callers in FUNCTIONS:
        op.execute((SQL / f"0002_{file}.sql").read_text("utf8"))
        op.execute(f"REVOKE ALL ON FUNCTION documind.{signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION documind.{signature} TO {callers}")
        op.execute(f"ALTER FUNCTION documind.{signature} OWNER TO {owner}")
    op.execute(f"REVOKE CREATE ON SCHEMA documind FROM {READER}, {COMMAND}")
    # Default privileges can give named roles EXECUTE even after revoking PUBLIC.
    op.execute("""
        DO $acl$
        BEGIN
            IF EXISTS (
                SELECT FROM pg_catalog.pg_proc AS p
                CROSS JOIN LATERAL pg_catalog.aclexplode(p.proacl) AS a
                WHERE p.pronamespace = 'documind'::regnamespace AND a.grantee <> p.proowner
                  AND (a.is_grantable OR (a.grantee <> 'documind_runtime'::regrole
                       AND NOT (p.proname = 'active_actor'
                                AND a.grantee = 'documind_commands'::regrole)))
            ) THEN
                RAISE EXCEPTION 'Unexpected default function grant';
            END IF;
        END
        $acl$
    """)
    for table, roles, clause in POLICIES:
        operation, condition = clause.split(" ", 1)
        name = roles.split(",")[0] + "_" + operation.lower()
        op.execute(f"CREATE POLICY {name} ON documind.{table} FOR {operation} TO {roles} {condition}")


def downgrade() -> None:
    for table, roles, clause in reversed(POLICIES):
        name = roles.split(",")[0] + "_" + clause.split(" ")[0].lower()
        op.execute(f"DROP POLICY {name} ON documind.{table}")
    for _, signature, _, _ in reversed(FUNCTIONS):
        op.execute(f"DROP FUNCTION documind.{signature}")
    for table in READS:
        op.execute(f"REVOKE ALL ON TABLE documind.{table} FROM {ROLES}")
    op.execute(f"REVOKE USAGE ON SCHEMA documind FROM {ROLES}")
