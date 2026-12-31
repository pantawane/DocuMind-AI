"""Initial private DocuMind schema.

Revision ID: 0001
Revises: None

Destructive downgrade for disposable databases only.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from migrations.pg_types import Vector

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TABLES = (
    "organizations",
    "profiles",
    "memberships",
    "documents",
    "document_versions",
    "document_chunks",
    "document_permissions",
    "ingestion_jobs",
    "conversations",
    "messages",
    "citations",
    "audit_logs",
    "feedback",
)


def upgrade() -> None:
    op.create_table(
        'organizations',
        sa.Column('slug', sa.Text(), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('allow_web', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('slug = lower(slug)', name=op.f('ck_organizations_slug_lowercase')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_organizations')),
        sa.UniqueConstraint('slug', name=op.f('uq_organizations_slug')),
        schema='documind'
    )

    op.create_table(
        'profiles',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('display_name', sa.Text(), nullable=True),
        sa.Column('active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_profiles')),
        schema='documind'
    )

    op.create_table(
        'memberships',
        sa.Column('profile_id', sa.UUID(), nullable=False),
        sa.Column('role', sa.Text(), nullable=False),
        sa.Column('active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("role IN ('employee', 'kb_admin', 'org_admin')",
            name=op.f('ck_memberships_role')),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_memberships_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['profile_id'],
            ['documind.profiles.id'],
            name=op.f('fk_memberships_profile_id_profiles'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_memberships')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_memberships_organization_id_id')),
        sa.UniqueConstraint('organization_id', 'profile_id',
            name=op.f('uq_memberships_organization_id_profile_id')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_memberships_profile_id'), 'memberships', ['profile_id'],
        schema='documind',
    )

    op.create_table(
        'documents',
        sa.Column('uploaded_by', sa.UUID(), nullable=False),
        sa.Column('filename', sa.Text(), nullable=False),
        sa.Column('active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['organization_id', 'uploaded_by'],
            ['documind.memberships.organization_id', 'documind.memberships.id'],
            name=op.f('fk_documents_organization_id_uploaded_by_memberships'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_documents_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_documents')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_documents_organization_id_id')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_documents_organization_id_uploaded_by'), 'documents', ['organization_id', 'uploaded_by'],
        schema='documind',
    )

    op.create_table(
        'document_versions',
        sa.Column('document_id', sa.UUID(), nullable=False),
        sa.Column('version_no', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.Text(), nullable=False),
        sa.Column('object_key', sa.Text(), nullable=False),
        sa.Column('bytes', sa.BigInteger(), nullable=False),
        sa.Column('status', sa.Text(), server_default='pending', nullable=False),
        sa.Column('active', sa.Boolean(), server_default=sa.text('false'), nullable=False),
        sa.Column('indexed_at', postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("NOT active OR status = 'indexed'",
            name=op.f('ck_document_versions_active_indexed')),
        sa.CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name=op.f('ck_document_versions_sha256_format')),
        sa.CheckConstraint("status IN ('pending', 'indexing', 'indexed', 'failed')",
            name=op.f('ck_document_versions_status')),
        sa.CheckConstraint('bytes >= 0', name=op.f('ck_document_versions_nonnegative_bytes')),
        sa.CheckConstraint('version_no > 0', name=op.f('ck_document_versions_positive_version')),
        sa.ForeignKeyConstraint(
            ['organization_id', 'document_id'],
            ['documind.documents.organization_id', 'documind.documents.id'],
            name=op.f('fk_document_versions_organization_id_document_id_documents'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_document_versions_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_document_versions')),
        sa.UniqueConstraint('organization_id', 'document_id', 'version_no',
            name=op.f('uq_document_versions_organization_id_document_id_version_no')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_document_versions_organization_id_id')),
        sa.UniqueConstraint('organization_id', 'object_key',
            name=op.f('uq_document_versions_organization_id_object_key')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_document_versions_organization_id_document_id_sha256'), 'document_versions', ['organization_id', 'document_id', 'sha256'],
        schema='documind',
    )
    op.create_index(
        'uq_document_versions_active', 'document_versions', ['organization_id', 'document_id'], unique=True,
        schema='documind',
        postgresql_where=sa.text('active'),
    )

    op.create_table(
        'document_chunks',
        sa.Column('version_id', sa.UUID(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('page', sa.Integer(), nullable=True),
        sa.Column('section', sa.Text(), nullable=True),
        sa.Column('embedding', Vector(384), nullable=False),
        sa.Column('model', sa.Text(), nullable=False),
        sa.Column('revision', sa.Text(), nullable=False),
        sa.Column('search', postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('english'::regconfig, body)", persisted=True), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('page >= 1', name=op.f('ck_document_chunks_positive_page')),
        sa.CheckConstraint('position >= 0', name=op.f('ck_document_chunks_nonnegative_position')),
        sa.ForeignKeyConstraint(
            ['organization_id', 'version_id'],
            ['documind.document_versions.organization_id', 'documind.document_versions.id'],
            name=op.f('fk_document_chunks_organization_id_version_id_document_versions'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_document_chunks_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_document_chunks')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_document_chunks_organization_id_id')),
        sa.UniqueConstraint('organization_id', 'version_id', 'position',
            name=op.f('uq_document_chunks_organization_id_version_id_position')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_document_chunks_search'), 'document_chunks', ['search'],
        schema='documind', postgresql_using='gin',
    )

    op.create_table(
        'document_permissions',
        sa.Column('document_id', sa.UUID(), nullable=False),
        sa.Column('member_id', sa.UUID(), nullable=False),
        sa.Column('permission', sa.Text(), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("permission IN ('read', 'write')",
            name=op.f('ck_document_permissions_permission')),
        sa.ForeignKeyConstraint(
            ['organization_id', 'document_id'],
            ['documind.documents.organization_id', 'documind.documents.id'],
            name=op.f('fk_document_permissions_organization_id_document_id_documents'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id', 'member_id'],
            ['documind.memberships.organization_id', 'documind.memberships.id'],
            name=op.f('fk_document_permissions_organization_id_member_id_memberships'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_document_permissions_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_document_permissions')),
        sa.UniqueConstraint('organization_id', 'document_id', 'member_id',
            name=op.f('uq_document_permissions_organization_id_document_id_member_id')),
        sa.UniqueConstraint('organization_id', 'id',
            name=op.f('uq_document_permissions_organization_id_id')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_document_permissions_organization_id_member_id'), 'document_permissions', ['organization_id', 'member_id'],
        schema='documind',
    )

    op.create_table(
        'ingestion_jobs',
        sa.Column('version_id', sa.UUID(), nullable=False),
        sa.Column('state', sa.Text(), nullable=False),
        sa.Column('attempts', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('error_code', sa.Text(), nullable=True),
        sa.Column('updated_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("state IN ('queued', 'running', 'succeeded', 'failed')",
            name=op.f('ck_ingestion_jobs_state')),
        sa.CheckConstraint('attempts >= 0', name=op.f('ck_ingestion_jobs_nonnegative_attempts')),
        sa.ForeignKeyConstraint(
            ['organization_id', 'version_id'],
            ['documind.document_versions.organization_id', 'documind.document_versions.id'],
            name=op.f('fk_ingestion_jobs_organization_id_version_id_document_versions'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_ingestion_jobs_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_ingestion_jobs')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_ingestion_jobs_organization_id_id')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_ingestion_jobs_organization_id_version_id'), 'ingestion_jobs', ['organization_id', 'version_id'],
        schema='documind',
    )
    op.create_index(
        op.f('ix_ingestion_jobs_state_created_at'), 'ingestion_jobs', ['state', 'created_at'],
        schema='documind',
    )
    op.create_index(
        'uq_ingestion_jobs_active', 'ingestion_jobs', ['organization_id', 'version_id'], unique=True,
        schema='documind',
        postgresql_where=sa.text("state IN ('queued', 'running')"),
    )

    op.create_table(
        'conversations',
        sa.Column('owner_id', sa.UUID(), nullable=False),
        sa.Column('title', sa.Text(), nullable=True),
        sa.Column('active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(
            ['organization_id', 'owner_id'],
            ['documind.memberships.organization_id', 'documind.memberships.id'],
            name=op.f('fk_conversations_organization_id_owner_id_memberships'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_conversations_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_conversations')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_conversations_organization_id_id')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_conversations_organization_id_owner_id_created_at'), 'conversations', ['organization_id', 'owner_id', 'created_at'],
        schema='documind',
    )

    op.create_table(
        'messages',
        sa.Column('conversation_id', sa.UUID(), nullable=False),
        sa.Column('role', sa.Text(), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('sequence_no', sa.Integer(), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("role IN ('user', 'assistant', 'system')", name=op.f('ck_messages_role')),
        sa.CheckConstraint('sequence_no > 0', name=op.f('ck_messages_positive_sequence')),
        sa.ForeignKeyConstraint(
            ['organization_id', 'conversation_id'],
            ['documind.conversations.organization_id', 'documind.conversations.id'],
            name=op.f('fk_messages_organization_id_conversation_id_conversations'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_messages_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_messages')),
        sa.UniqueConstraint('organization_id', 'conversation_id', 'sequence_no',
            name=op.f('uq_messages_organization_id_conversation_id_sequence_no')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_messages_organization_id_id')),
        schema='documind'
    )

    op.create_table(
        'citations',
        sa.Column('message_id', sa.UUID(), nullable=False),
        sa.Column('ordinal', sa.Integer(), nullable=False),
        sa.Column('chunk_id', sa.UUID(), nullable=True),
        sa.Column('web_url', sa.Text(), nullable=True),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("web_url ~* '^https://[^/?#[:space:]]+[^[:space:]]*$'",
            name=op.f('ck_citations_https_url')),
        sa.CheckConstraint('(chunk_id IS NULL) <> (web_url IS NULL)', name=op.f('ck_citations_one_source')),
        sa.CheckConstraint('ordinal > 0', name=op.f('ck_citations_positive_ordinal')),
        sa.ForeignKeyConstraint(
            ['organization_id', 'chunk_id'],
            ['documind.document_chunks.organization_id', 'documind.document_chunks.id'],
            name=op.f('fk_citations_organization_id_chunk_id_document_chunks'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id', 'message_id'],
            ['documind.messages.organization_id', 'documind.messages.id'],
            name=op.f('fk_citations_organization_id_message_id_messages'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_citations_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_citations')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_citations_organization_id_id')),
        sa.UniqueConstraint('organization_id', 'message_id', 'ordinal',
            name=op.f('uq_citations_organization_id_message_id_ordinal')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_citations_organization_id_chunk_id'), 'citations', ['organization_id', 'chunk_id'],
        schema='documind',
    )

    op.create_table(
        'audit_logs',
        sa.Column('actor_id', sa.UUID(), nullable=True),
        sa.Column('request_id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('event', sa.Text(), nullable=False),
        sa.Column('outcome', sa.Text(), nullable=False),
        sa.Column('duration_ms', sa.Integer(), nullable=True),
        sa.Column('metadata', postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('duration_ms >= 0', name=op.f('ck_audit_logs_nonnegative_duration')),
        sa.ForeignKeyConstraint(
            ['organization_id', 'actor_id'],
            ['documind.memberships.organization_id', 'documind.memberships.id'],
            name=op.f('fk_audit_logs_organization_id_actor_id_memberships'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_audit_logs_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_audit_logs')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_audit_logs_organization_id_id')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_audit_logs_organization_id_actor_id'), 'audit_logs', ['organization_id', 'actor_id'],
        schema='documind',
    )
    op.create_index(
        op.f('ix_audit_logs_organization_id_created_at'), 'audit_logs', ['organization_id', 'created_at'],
        schema='documind',
    )
    op.create_index(
        op.f('ix_audit_logs_request_id'), 'audit_logs', ['request_id'],
        schema='documind',
    )

    op.create_table(
        'feedback',
        sa.Column('message_id', sa.UUID(), nullable=False),
        sa.Column('member_id', sa.UUID(), nullable=False),
        sa.Column('rating', sa.SmallInteger(), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('organization_id', sa.UUID(), nullable=False),
        sa.Column('id', sa.UUID(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('created_at', postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('rating IN (-1, 1)', name=op.f('ck_feedback_rating')),
        sa.ForeignKeyConstraint(
            ['organization_id', 'member_id'],
            ['documind.memberships.organization_id', 'documind.memberships.id'],
            name=op.f('fk_feedback_organization_id_member_id_memberships'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id', 'message_id'],
            ['documind.messages.organization_id', 'documind.messages.id'],
            name=op.f('fk_feedback_organization_id_message_id_messages'),
            ondelete='RESTRICT',
        ),
        sa.ForeignKeyConstraint(
            ['organization_id'],
            ['documind.organizations.id'],
            name=op.f('fk_feedback_organization_id_organizations'),
            ondelete='RESTRICT',
        ),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_feedback')),
        sa.UniqueConstraint('organization_id', 'id', name=op.f('uq_feedback_organization_id_id')),
        sa.UniqueConstraint('organization_id', 'message_id', 'member_id',
            name=op.f('uq_feedback_organization_id_message_id_member_id')),
        schema='documind'
    )
    op.create_index(
        op.f('ix_feedback_organization_id_member_id'), 'feedback', ['organization_id', 'member_id'],
        schema='documind',
    )

    for table in TABLES:
        op.execute(f"ALTER TABLE documind.{table} ENABLE ROW LEVEL SECURITY")

    # Remove direct grants from installation defaults on new tables. Never
    # target ALL TABLES, which could include objects outside this revision.
    tables = ", ".join(f"documind.{name}" for name in (*TABLES, "alembic_version"))
    op.execute("REVOKE ALL ON SCHEMA documind FROM PUBLIC")
    op.execute(f"REVOKE ALL ON TABLE {tables} FROM PUBLIC")
    for role in ("anon", "authenticated", "service_role"):
        op.execute(f"""
            DO $revoke$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = '{role}') THEN
                    REVOKE ALL ON SCHEMA documind FROM {role};
                    REVOKE ALL ON TABLE {tables} FROM {role};
                END IF;
            END;
            $revoke$
        """)


def downgrade() -> None:
    """Delete all application data. Retain the schema, its ACL and pgvector."""
    for table in reversed(TABLES):
        # PostgreSQL removes this table's local indexes and constraints with it.
        op.drop_table(table, schema="documind")
