BEGIN;

SET LOCAL statement_timeout = 60000;

SET LOCAL lock_timeout = 5000;

SET LOCAL search_path = pg_catalog, pg_temp;

DO $preflight$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_extension e
        JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
        WHERE e.extname = 'vector' AND n.nspname = 'extensions'
    ) THEN
        RAISE EXCEPTION 'Expected vector in extensions';
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_catalog.pg_roles
        WHERE rolname = current_user AND (rolsuper OR rolbypassrls)
    ) OR current_user IN ('anon', 'authenticated', 'service_role') THEN
        RAISE EXCEPTION 'Use a dedicated migration owner';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = 'documind') THEN
        CREATE SCHEMA IF NOT EXISTS documind;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_catalog.pg_namespace
        WHERE nspname = 'documind' AND nspowner = (
            SELECT oid FROM pg_catalog.pg_roles WHERE rolname = current_user
        )
    ) THEN
        RAISE EXCEPTION 'Unexpected documind owner';
    END IF;
END;
$preflight$;

CREATE TABLE documind.alembic_version (
    version_num VARCHAR(32) NOT NULL,
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

-- Running upgrade  -> 0001

CREATE TABLE documind.organizations (
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    active BOOLEAN DEFAULT true NOT NULL,
    allow_web BOOLEAN DEFAULT false NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_organizations PRIMARY KEY (id),
    CONSTRAINT ck_organizations_slug_lowercase CHECK (slug = lower(slug)),
    CONSTRAINT uq_organizations_slug UNIQUE (slug)
);

CREATE TABLE documind.profiles (
    id UUID NOT NULL,
    display_name TEXT,
    active BOOLEAN DEFAULT true NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_profiles PRIMARY KEY (id)
);

CREATE TABLE documind.memberships (
    profile_id UUID NOT NULL,
    role TEXT NOT NULL,
    active BOOLEAN DEFAULT true NOT NULL,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_memberships PRIMARY KEY (id),
    CONSTRAINT ck_memberships_role CHECK (role IN ('employee', 'kb_admin', 'org_admin')),
    CONSTRAINT fk_memberships_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT fk_memberships_profile_id_profiles FOREIGN KEY(profile_id) REFERENCES documind.profiles (id) ON DELETE RESTRICT,
    CONSTRAINT uq_memberships_organization_id_id UNIQUE (organization_id, id),
    CONSTRAINT uq_memberships_organization_id_profile_id UNIQUE (organization_id, profile_id)
);

CREATE INDEX ix_memberships_profile_id ON documind.memberships (profile_id);

CREATE TABLE documind.documents (
    uploaded_by UUID NOT NULL,
    filename TEXT NOT NULL,
    active BOOLEAN DEFAULT true NOT NULL,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_documents PRIMARY KEY (id),
    CONSTRAINT fk_documents_organization_id_uploaded_by_memberships FOREIGN KEY(organization_id, uploaded_by) REFERENCES documind.memberships (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_documents_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_documents_organization_id_id UNIQUE (organization_id, id)
);

CREATE INDEX ix_documents_organization_id_uploaded_by ON documind.documents (organization_id, uploaded_by);

CREATE TABLE documind.document_versions (
    document_id UUID NOT NULL,
    version_no INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    object_key TEXT NOT NULL,
    bytes BIGINT NOT NULL,
    status TEXT DEFAULT 'pending' NOT NULL,
    active BOOLEAN DEFAULT false NOT NULL,
    indexed_at TIMESTAMP WITH TIME ZONE,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_document_versions PRIMARY KEY (id),
    CONSTRAINT ck_document_versions_active_indexed CHECK (NOT active OR status = 'indexed'),
    CONSTRAINT ck_document_versions_sha256_format CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_document_versions_status CHECK (status IN ('pending', 'indexing', 'indexed', 'failed')),
    CONSTRAINT ck_document_versions_nonnegative_bytes CHECK (bytes >= 0),
    CONSTRAINT ck_document_versions_positive_version CHECK (version_no > 0),
    CONSTRAINT fk_document_versions_organization_id_document_id_documents FOREIGN KEY(organization_id, document_id) REFERENCES documind.documents (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_document_versions_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_document_versions_organization_id_document_id_version_no UNIQUE (organization_id, document_id, version_no),
    CONSTRAINT uq_document_versions_organization_id_id UNIQUE (organization_id, id),
    CONSTRAINT uq_document_versions_organization_id_object_key UNIQUE (organization_id, object_key)
);

CREATE INDEX ix_document_versions_organization_id_document_id_sha256 ON documind.document_versions (organization_id, document_id, sha256);

CREATE UNIQUE INDEX uq_document_versions_active ON documind.document_versions (organization_id, document_id) WHERE active;

CREATE TABLE documind.document_chunks (
    version_id UUID NOT NULL,
    position INTEGER NOT NULL,
    body TEXT NOT NULL,
    page INTEGER,
    section TEXT,
    embedding extensions.vector(384) NOT NULL,
    model TEXT NOT NULL,
    revision TEXT NOT NULL,
    search TSVECTOR GENERATED ALWAYS AS (to_tsvector('english'::regconfig, body)) STORED NOT NULL,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_document_chunks PRIMARY KEY (id),
    CONSTRAINT ck_document_chunks_positive_page CHECK (page >= 1),
    CONSTRAINT ck_document_chunks_nonnegative_position CHECK (position >= 0),
    CONSTRAINT fk_document_chunks_organization_id_version_id_document_versions FOREIGN KEY(organization_id, version_id) REFERENCES documind.document_versions (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_document_chunks_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_document_chunks_organization_id_id UNIQUE (organization_id, id),
    CONSTRAINT uq_document_chunks_organization_id_version_id_position UNIQUE (organization_id, version_id, position)
);

CREATE INDEX ix_document_chunks_search ON documind.document_chunks USING gin (search);

CREATE TABLE documind.document_permissions (
    document_id UUID NOT NULL,
    member_id UUID NOT NULL,
    permission TEXT NOT NULL,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_document_permissions PRIMARY KEY (id),
    CONSTRAINT ck_document_permissions_permission CHECK (permission IN ('read', 'write')),
    CONSTRAINT fk_document_permissions_organization_id_document_id_documents FOREIGN KEY(organization_id, document_id) REFERENCES documind.documents (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_document_permissions_organization_id_member_id_memberships FOREIGN KEY(organization_id, member_id) REFERENCES documind.memberships (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_document_permissions_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_document_permissions_organization_id_document_id_member_id UNIQUE (organization_id, document_id, member_id),
    CONSTRAINT uq_document_permissions_organization_id_id UNIQUE (organization_id, id)
);

CREATE INDEX ix_document_permissions_organization_id_member_id ON documind.document_permissions (organization_id, member_id);

CREATE TABLE documind.ingestion_jobs (
    version_id UUID NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER DEFAULT 0 NOT NULL,
    error_code TEXT,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_ingestion_jobs PRIMARY KEY (id),
    CONSTRAINT ck_ingestion_jobs_state CHECK (state IN ('queued', 'running', 'succeeded', 'failed')),
    CONSTRAINT ck_ingestion_jobs_nonnegative_attempts CHECK (attempts >= 0),
    CONSTRAINT fk_ingestion_jobs_organization_id_version_id_document_versions FOREIGN KEY(organization_id, version_id) REFERENCES documind.document_versions (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_ingestion_jobs_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_ingestion_jobs_organization_id_id UNIQUE (organization_id, id)
);

CREATE INDEX ix_ingestion_jobs_organization_id_version_id ON documind.ingestion_jobs (organization_id, version_id);

CREATE INDEX ix_ingestion_jobs_state_created_at ON documind.ingestion_jobs (state, created_at);

CREATE UNIQUE INDEX uq_ingestion_jobs_active ON documind.ingestion_jobs (organization_id, version_id) WHERE state IN ('queued', 'running');

CREATE TABLE documind.conversations (
    owner_id UUID NOT NULL,
    title TEXT,
    active BOOLEAN DEFAULT true NOT NULL,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_conversations PRIMARY KEY (id),
    CONSTRAINT fk_conversations_organization_id_owner_id_memberships FOREIGN KEY(organization_id, owner_id) REFERENCES documind.memberships (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_conversations_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_conversations_organization_id_id UNIQUE (organization_id, id)
);

CREATE INDEX ix_conversations_organization_id_owner_id_created_at ON documind.conversations (organization_id, owner_id, created_at);

CREATE TABLE documind.messages (
    conversation_id UUID NOT NULL,
    role TEXT NOT NULL,
    body TEXT NOT NULL,
    sequence_no INTEGER NOT NULL,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_messages PRIMARY KEY (id),
    CONSTRAINT ck_messages_role CHECK (role IN ('user', 'assistant', 'system')),
    CONSTRAINT ck_messages_positive_sequence CHECK (sequence_no > 0),
    CONSTRAINT fk_messages_organization_id_conversation_id_conversations FOREIGN KEY(organization_id, conversation_id) REFERENCES documind.conversations (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_messages_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_messages_organization_id_conversation_id_sequence_no UNIQUE (organization_id, conversation_id, sequence_no),
    CONSTRAINT uq_messages_organization_id_id UNIQUE (organization_id, id)
);

CREATE TABLE documind.citations (
    message_id UUID NOT NULL,
    ordinal INTEGER NOT NULL,
    chunk_id UUID,
    web_url TEXT,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_citations PRIMARY KEY (id),
    CONSTRAINT ck_citations_https_url CHECK (web_url ~* '^https://[^/?#[:space:]]+[^[:space:]]*$'),
    CONSTRAINT ck_citations_one_source CHECK ((chunk_id IS NULL) <> (web_url IS NULL)),
    CONSTRAINT ck_citations_positive_ordinal CHECK (ordinal > 0),
    CONSTRAINT fk_citations_organization_id_chunk_id_document_chunks FOREIGN KEY(organization_id, chunk_id) REFERENCES documind.document_chunks (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_citations_organization_id_message_id_messages FOREIGN KEY(organization_id, message_id) REFERENCES documind.messages (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_citations_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_citations_organization_id_id UNIQUE (organization_id, id),
    CONSTRAINT uq_citations_organization_id_message_id_ordinal UNIQUE (organization_id, message_id, ordinal)
);

CREATE INDEX ix_citations_organization_id_chunk_id ON documind.citations (organization_id, chunk_id);

CREATE TABLE documind.audit_logs (
    actor_id UUID,
    request_id UUID DEFAULT gen_random_uuid() NOT NULL,
    event TEXT NOT NULL,
    outcome TEXT NOT NULL,
    duration_ms INTEGER,
    metadata JSONB DEFAULT '{}'::jsonb NOT NULL,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_audit_logs PRIMARY KEY (id),
    CONSTRAINT ck_audit_logs_nonnegative_duration CHECK (duration_ms >= 0),
    CONSTRAINT fk_audit_logs_organization_id_actor_id_memberships FOREIGN KEY(organization_id, actor_id) REFERENCES documind.memberships (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_audit_logs_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_audit_logs_organization_id_id UNIQUE (organization_id, id)
);

CREATE INDEX ix_audit_logs_organization_id_actor_id ON documind.audit_logs (organization_id, actor_id);

CREATE INDEX ix_audit_logs_organization_id_created_at ON documind.audit_logs (organization_id, created_at);

CREATE INDEX ix_audit_logs_request_id ON documind.audit_logs (request_id);

CREATE TABLE documind.feedback (
    message_id UUID NOT NULL,
    member_id UUID NOT NULL,
    rating SMALLINT NOT NULL,
    note TEXT,
    organization_id UUID NOT NULL,
    id UUID DEFAULT gen_random_uuid() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_feedback PRIMARY KEY (id),
    CONSTRAINT ck_feedback_rating CHECK (rating IN (-1, 1)),
    CONSTRAINT fk_feedback_organization_id_member_id_memberships FOREIGN KEY(organization_id, member_id) REFERENCES documind.memberships (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_feedback_organization_id_message_id_messages FOREIGN KEY(organization_id, message_id) REFERENCES documind.messages (organization_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_feedback_organization_id_organizations FOREIGN KEY(organization_id) REFERENCES documind.organizations (id) ON DELETE RESTRICT,
    CONSTRAINT uq_feedback_organization_id_id UNIQUE (organization_id, id),
    CONSTRAINT uq_feedback_organization_id_message_id_member_id UNIQUE (organization_id, message_id, member_id)
);

CREATE INDEX ix_feedback_organization_id_member_id ON documind.feedback (organization_id, member_id);

ALTER TABLE documind.organizations ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.profiles ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.memberships ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.documents ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.document_versions ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.document_chunks ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.document_permissions ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.ingestion_jobs ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.conversations ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.messages ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.citations ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.audit_logs ENABLE ROW LEVEL SECURITY;

ALTER TABLE documind.feedback ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON SCHEMA documind FROM PUBLIC;

REVOKE ALL ON TABLE documind.organizations, documind.profiles, documind.memberships, documind.documents, documind.document_versions, documind.document_chunks, documind.document_permissions, documind.ingestion_jobs, documind.conversations, documind.messages, documind.citations, documind.audit_logs, documind.feedback, documind.alembic_version FROM PUBLIC;

DO $revoke$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
                    REVOKE ALL ON SCHEMA documind FROM anon;
                    REVOKE ALL ON TABLE documind.organizations, documind.profiles, documind.memberships, documind.documents, documind.document_versions, documind.document_chunks, documind.document_permissions, documind.ingestion_jobs, documind.conversations, documind.messages, documind.citations, documind.audit_logs, documind.feedback, documind.alembic_version FROM anon;
                END IF;
            END;
            $revoke$;

DO $revoke$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
                    REVOKE ALL ON SCHEMA documind FROM authenticated;
                    REVOKE ALL ON TABLE documind.organizations, documind.profiles, documind.memberships, documind.documents, documind.document_versions, documind.document_chunks, documind.document_permissions, documind.ingestion_jobs, documind.conversations, documind.messages, documind.citations, documind.audit_logs, documind.feedback, documind.alembic_version FROM authenticated;
                END IF;
            END;
            $revoke$;

DO $revoke$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'service_role') THEN
                    REVOKE ALL ON SCHEMA documind FROM service_role;
                    REVOKE ALL ON TABLE documind.organizations, documind.profiles, documind.memberships, documind.documents, documind.document_versions, documind.document_chunks, documind.document_permissions, documind.ingestion_jobs, documind.conversations, documind.messages, documind.citations, documind.audit_logs, documind.feedback, documind.alembic_version FROM service_role;
                END IF;
            END;
            $revoke$;

INSERT INTO documind.alembic_version (version_num) VALUES ('0001') RETURNING documind.alembic_version.version_num;

COMMIT;
