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

-- Running upgrade 0001 -> 0002

-- Role creation, managed extension grants and cluster-wide permissions belong
-- to the administrator. Refuse unexpected authority instead of altering it.
DO $check$
DECLARE
    principal record;
BEGIN
    IF (SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname IN
        ('documind_runtime','documind_reader','documind_commands')) <> 3 THEN
        RAISE EXCEPTION 'Missing dedicated roles for 0002';
    END IF;
    IF EXISTS (SELECT FROM pg_catalog.pg_policies WHERE schemaname = 'documind')
       OR EXISTS (SELECT FROM pg_catalog.pg_proc WHERE pronamespace = 'documind'::regnamespace)
       OR (SELECT count(*) FROM pg_catalog.pg_class
           WHERE relnamespace = 'documind'::regnamespace AND relkind = 'r'
             AND relowner = current_user::regrole AND relrowsecurity) <> 13 THEN
        RAISE EXCEPTION 'Expected pristine 0001 security state';
    END IF;
    IF EXISTS (
        SELECT FROM pg_catalog.pg_roles AS r
        WHERE r.rolname IN ('anon','authenticated','service_role')
          AND (pg_catalog.has_schema_privilege(r.oid, 'documind', 'USAGE,CREATE')
               OR pg_catalog.pg_has_role(r.oid, current_user, 'MEMBER'))
    ) THEN
        RAISE EXCEPTION 'Review API role access before applying 0002';
    END IF;
    FOR principal IN SELECT * FROM pg_catalog.pg_roles
        WHERE rolname IN ('documind_runtime','documind_reader','documind_commands')
    LOOP
        IF principal.rolsuper OR principal.rolbypassrls OR principal.rolcreaterole
           OR principal.rolcreatedb OR principal.rolreplication
           OR principal.rolcanlogin <> (principal.rolname = 'documind_runtime')
           OR EXISTS (SELECT FROM pg_catalog.pg_auth_members
                      WHERE member = principal.oid OR
                        (roleid = principal.oid AND (member <> current_user::regrole
                         OR principal.rolname = 'documind_runtime'
                         OR admin_option OR inherit_option OR NOT set_option)))
           OR (principal.rolname <> 'documind_runtime' AND NOT EXISTS (
               SELECT FROM pg_catalog.pg_auth_members
               WHERE roleid = principal.oid AND member = current_user::regrole))
           OR pg_catalog.has_database_privilege(principal.oid, current_database(), 'CREATE,TEMP')
           OR EXISTS (SELECT FROM pg_catalog.pg_namespace AS n
                      WHERE pg_catalog.has_schema_privilege(principal.oid, n.oid, 'CREATE'))
           OR pg_catalog.has_schema_privilege(principal.oid, 'documind', 'USAGE')
           OR EXISTS (SELECT FROM pg_catalog.pg_class AS c
                      WHERE c.relnamespace = 'documind'::regnamespace AND c.relkind = 'r'
                        AND (EXISTS (SELECT FROM pg_catalog.aclexplode(c.relacl) AS acl
                                     WHERE acl.grantee IN (0, principal.oid))
                          OR pg_catalog.has_table_privilege(principal.oid, c.oid,
                             'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES')
                          OR pg_catalog.has_any_column_privilege(principal.oid, c.oid,
                             'SELECT,INSERT,UPDATE,REFERENCES'))) THEN
            RAISE EXCEPTION 'Unexpected authority on 0002 role';
        END IF;
    END LOOP;
    IF NOT pg_catalog.has_schema_privilege('documind_runtime', 'extensions', 'USAGE')
       OR NOT pg_catalog.has_type_privilege('documind_runtime', 'extensions.vector', 'USAGE') THEN
        RAISE EXCEPTION 'Missing administrator-provisioned vector access';
    END IF;
END
$check$;;

GRANT USAGE ON SCHEMA documind TO documind_runtime, documind_reader, documind_commands;

GRANT SELECT (id, display_name, active, created_at) ON documind.profiles TO documind_runtime;

GRANT SELECT (id, name, active, allow_web) ON documind.organizations TO documind_runtime;

GRANT SELECT (id, organization_id, profile_id, active, role) ON documind.memberships TO documind_runtime;

GRANT SELECT (id, organization_id, active, filename) ON documind.documents TO documind_runtime;

GRANT SELECT (id, organization_id, document_id, member_id, permission) ON documind.document_permissions TO documind_runtime;

GRANT SELECT (id, organization_id, document_id, version_no, active, status) ON documind.document_versions TO documind_runtime;

GRANT SELECT (id, organization_id, version_id, position, body, page, section, embedding, model, revision, search) ON documind.document_chunks TO documind_runtime;

GRANT SELECT (id, organization_id, version_id, state, updated_at) ON documind.ingestion_jobs TO documind_runtime;

GRANT SELECT (id, organization_id, owner_id, active, title) ON documind.conversations TO documind_runtime;

GRANT SELECT (id, organization_id, conversation_id, role, body, sequence_no) ON documind.messages TO documind_runtime;

GRANT SELECT (id, organization_id, message_id, ordinal, chunk_id, web_url) ON documind.citations TO documind_runtime;

GRANT SELECT (id, organization_id, message_id, member_id, rating, note) ON documind.feedback TO documind_runtime;

GRANT SELECT (id, organization_id, actor_id, request_id, event, outcome, duration_ms, metadata, created_at) ON documind.audit_logs TO documind_runtime;

GRANT SELECT (id, active) ON documind.profiles TO documind_reader;

GRANT SELECT (id, active, allow_web) ON documind.organizations TO documind_reader;

GRANT SELECT (id, organization_id, profile_id, active, role) ON documind.memberships TO documind_reader;

GRANT SELECT (id, organization_id, active) ON documind.documents TO documind_reader;

GRANT SELECT (organization_id, document_id, member_id, permission) ON documind.document_permissions TO documind_reader;

GRANT SELECT (id, organization_id, document_id, active, status) ON documind.document_versions TO documind_reader;

GRANT SELECT (id, organization_id, version_id) ON documind.document_chunks TO documind_reader;

GRANT SELECT (id, organization_id, owner_id, active) ON documind.conversations TO documind_reader;

GRANT SELECT (id, organization_id, conversation_id, role) ON documind.messages TO documind_reader;

GRANT SELECT (organization_id, message_id, ordinal, chunk_id) ON documind.citations TO documind_reader;

GRANT INSERT (id), UPDATE (display_name) ON documind.profiles TO documind_runtime;

GRANT SELECT (id, active), UPDATE (active) ON documind.profiles TO documind_commands;

GRANT SELECT (id, active), UPDATE (active) ON documind.organizations TO documind_commands;

GRANT SELECT (id, organization_id, profile_id, active, role), INSERT (organization_id, profile_id, role), UPDATE (role, active) ON documind.memberships TO documind_commands;

GRANT SELECT (organization_id, member_id), DELETE ON documind.document_permissions TO documind_commands;

GRANT INSERT (organization_id, actor_id, request_id, event, outcome, duration_ms, metadata) ON documind.audit_logs TO documind_commands;

GRANT CREATE ON SCHEMA documind TO documind_reader, documind_commands;

CREATE FUNCTION documind.active_actor()
RETURNS TABLE (member_id uuid, tenant_id uuid, member_role text)
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $actor$
    SELECT m.id, m.organization_id, m.role
    FROM documind.memberships AS m
    JOIN documind.profiles AS p ON p.id = m.profile_id
    JOIN documind.organizations AS o ON o.id = m.organization_id
    WHERE p.active AND m.active AND o.active
      AND p.id::text = pg_catalog.current_setting('app.current_profile_id', true)
      AND o.id::text = pg_catalog.current_setting('app.current_organization_id', true)
      AND p.id <> '00000000-0000-0000-0000-000000000000'
      AND o.id <> '00000000-0000-0000-0000-000000000000'
$actor$;;

REVOKE ALL ON FUNCTION documind.active_actor() FROM PUBLIC;

GRANT EXECUTE ON FUNCTION documind.active_actor() TO documind_runtime, documind_commands;

ALTER FUNCTION documind.active_actor() OWNER TO documind_reader;

-- Read the COMPLETE citation set for an owned assistant message. Only the
-- chunk side of the left join is subject to document visibility filtering.
CREATE FUNCTION documind.readable_answer(answer_id uuid)
RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $answer$
    SELECT EXISTS (
        SELECT 1
        FROM documind.messages AS m
        JOIN documind.conversations AS c
          ON (c.organization_id, c.id) = (m.organization_id, m.conversation_id)
        JOIN documind.organizations AS o ON o.id = c.organization_id
        JOIN documind.citations AS s
          ON (s.organization_id, s.message_id) = (m.organization_id, m.id)
        LEFT JOIN documind.document_chunks AS k
          ON (k.organization_id, k.id) = (s.organization_id, s.chunk_id)
        WHERE m.id = answer_id AND m.role = 'assistant'
        GROUP BY m.id
        HAVING pg_catalog.count(*) = pg_catalog.max(s.ordinal)
           AND pg_catalog.bool_and(CASE WHEN s.chunk_id IS NULL THEN o.allow_web
                                       ELSE k.id IS NOT NULL END)
    )
$answer$;;

REVOKE ALL ON FUNCTION documind.readable_answer(uuid) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION documind.readable_answer(uuid) TO documind_runtime;

ALTER FUNCTION documind.readable_answer(uuid) OWNER TO documind_reader;

CREATE FUNCTION documind.record_denial(expected_member uuid, request_uuid uuid, elapsed_ms integer)
RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $denial$
BEGIN
    INSERT INTO documind.audit_logs
        (organization_id, actor_id, request_id, event, outcome, duration_ms)
    SELECT a.tenant_id, a.member_id, request_uuid, 'authorization.denied', 'denied', elapsed_ms
    FROM documind.active_actor() AS a
    WHERE a.member_id = expected_member
      AND expected_member <> '00000000-0000-0000-0000-000000000000'
      AND request_uuid <> '00000000-0000-0000-0000-000000000000'
      AND (elapsed_ms IS NULL OR elapsed_ms >= 0);
    RETURN FOUND;
END
$denial$;;

REVOKE ALL ON FUNCTION documind.record_denial(uuid, uuid, integer) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION documind.record_denial(uuid, uuid, integer) TO documind_runtime;

ALTER FUNCTION documind.record_denial(uuid, uuid, integer) OWNER TO documind_commands;

-- Only target resources and the server-generated correlation ID are inputs.
-- The caller cannot supply an acting member, organization, event or metadata.
CREATE FUNCTION documind.manage_member(
    operation text, target uuid, new_role text, request_uuid uuid
) RETURNS uuid
LANGUAGE plpgsql VOLATILE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $command$
DECLARE
    tenant uuid;
    actor uuid;
    subject uuid;
    affected uuid;
    target_profile uuid;
    old_role text;
    action_name text;
BEGIN
    IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION USING ERRCODE = 'DM503';
    END IF;
    IF operation IS NULL OR operation NOT IN ('add','change','remove')
       OR target IS NULL OR target = '00000000-0000-0000-0000-000000000000'
       OR request_uuid IS NULL
       OR (operation = 'remove') IS DISTINCT FROM (new_role IS NULL)
       OR new_role NOT IN ('employee','kb_admin','org_admin') THEN
        RAISE EXCEPTION USING ERRCODE = 'DM403';
    END IF;

    SELECT a.tenant_id INTO tenant FROM documind.active_actor() AS a
    WHERE a.member_role = 'org_admin';
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'DM403';
    END IF;
    PERFORM o.id FROM documind.organizations AS o
    WHERE o.id = tenant AND o.active FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'DM403';
    END IF;

    -- A separate statement after waiting sees concurrent revocations.
    -- Profiles span organizations. Shared locks block deactivation without
    -- serializing administrators reading the same profiles in other tenants.
    SELECT m.id, p.id INTO actor, subject
    FROM documind.memberships AS m
    JOIN documind.profiles AS p ON p.id = m.profile_id
    WHERE m.organization_id = tenant AND m.role = 'org_admin' AND m.active
      AND p.active AND p.id::text = pg_catalog.current_setting('app.current_profile_id', true)
    FOR SHARE OF m, p;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = 'DM403';
    END IF;

    IF operation = 'add' THEN
        IF target = subject THEN
            RAISE EXCEPTION USING ERRCODE = 'DM403';
        END IF;
        PERFORM p.id FROM documind.profiles AS p WHERE p.id = target AND p.active FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING ERRCODE = 'DM404';
        END IF;
        IF EXISTS (SELECT FROM documind.memberships AS m
                   WHERE m.organization_id = tenant AND m.profile_id = target) THEN
            RAISE EXCEPTION USING ERRCODE = 'DM409';
        END IF;
        INSERT INTO documind.memberships (organization_id, profile_id, role)
        VALUES (tenant, target, new_role) RETURNING id INTO affected;
        action_name := 'membership.added';
    ELSE
        SELECT m.id, m.profile_id, m.role INTO affected, target_profile, old_role
        FROM documind.memberships AS m
        WHERE m.organization_id = tenant AND m.id = target AND m.active FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION USING ERRCODE = 'DM404';
        END IF;
        IF actor = affected AND new_role = 'org_admin' THEN
            RAISE EXCEPTION USING ERRCODE = 'DM403';
        END IF;
        IF old_role = 'org_admin' AND new_role IS DISTINCT FROM 'org_admin' THEN
            PERFORM m.id FROM documind.memberships AS m
            JOIN documind.profiles AS p ON p.id = m.profile_id
            WHERE m.organization_id = tenant AND m.id <> affected
              AND m.active AND p.active AND m.role = 'org_admin'
            ORDER BY m.id LIMIT 1 FOR SHARE OF m, p;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'DMLAD';
            END IF;
        END IF;
        IF operation = 'remove' THEN
            UPDATE documind.memberships SET active = false
            WHERE organization_id = tenant AND id = affected AND active;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'DM503';
            END IF;
            DELETE FROM documind.document_permissions
            WHERE organization_id = tenant AND member_id = affected;
            action_name := 'membership.removed';
        ELSE
            PERFORM p.id FROM documind.profiles AS p
            WHERE p.id = target_profile AND p.active FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'DM404';
            END IF;
            UPDATE documind.memberships SET role = new_role
            WHERE organization_id = tenant AND id = affected AND active;
            IF NOT FOUND THEN
                RAISE EXCEPTION USING ERRCODE = 'DM503';
            END IF;
            action_name := 'membership.role_changed';
        END IF;
    END IF;
    INSERT INTO documind.audit_logs (organization_id, actor_id, request_id, event, outcome, metadata)
    VALUES (tenant, actor, request_uuid, action_name, 'success',
            pg_catalog.jsonb_build_object('membership_id', affected, 'role', coalesce(new_role, old_role)));
    RETURN affected;
END
$command$;;

REVOKE ALL ON FUNCTION documind.manage_member(text, uuid, text, uuid) FROM PUBLIC;

GRANT EXECUTE ON FUNCTION documind.manage_member(text, uuid, text, uuid) TO documind_runtime;

ALTER FUNCTION documind.manage_member(text, uuid, text, uuid) OWNER TO documind_commands;

REVOKE CREATE ON SCHEMA documind FROM documind_reader, documind_commands;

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
        $acl$;

CREATE POLICY documind_reader_select ON documind.profiles FOR SELECT TO documind_reader USING (active AND id::text = pg_catalog.current_setting('app.current_profile_id', true) AND id <> '00000000-0000-0000-0000-000000000000');

CREATE POLICY documind_reader_select ON documind.organizations FOR SELECT TO documind_reader USING (active AND id::text = pg_catalog.current_setting('app.current_organization_id', true) AND id <> '00000000-0000-0000-0000-000000000000');

CREATE POLICY documind_reader_select ON documind.memberships FOR SELECT TO documind_reader USING (active AND organization_id::text = pg_catalog.current_setting('app.current_organization_id', true) AND organization_id <> '00000000-0000-0000-0000-000000000000' AND profile_id::text = pg_catalog.current_setting('app.current_profile_id', true));

CREATE POLICY documind_runtime_select ON documind.profiles FOR SELECT TO documind_runtime USING ((id::text = pg_catalog.current_setting('app.current_profile_id', true) AND id <> '00000000-0000-0000-0000-000000000000' AND pg_catalog.current_setting('app.current_organization_id', true) = '' AND pg_catalog.current_setting('app.profile_only', true) = '1') OR (active AND id::text = pg_catalog.current_setting('app.current_profile_id', true) AND id <> '00000000-0000-0000-0000-000000000000' AND EXISTS (SELECT FROM documind.active_actor())));

CREATE POLICY documind_runtime_insert ON documind.profiles FOR INSERT TO documind_runtime WITH CHECK (active AND id::text = pg_catalog.current_setting('app.current_profile_id', true) AND id <> '00000000-0000-0000-0000-000000000000' AND pg_catalog.current_setting('app.current_organization_id', true) = '' AND pg_catalog.current_setting('app.profile_only', true) = '1');

CREATE POLICY documind_runtime_update ON documind.profiles FOR UPDATE TO documind_runtime USING (active AND id::text = pg_catalog.current_setting('app.current_profile_id', true) AND id <> '00000000-0000-0000-0000-000000000000' AND pg_catalog.current_setting('app.current_organization_id', true) = '' AND pg_catalog.current_setting('app.profile_only', true) = '1') WITH CHECK (active AND id::text = pg_catalog.current_setting('app.current_profile_id', true) AND id <> '00000000-0000-0000-0000-000000000000' AND pg_catalog.current_setting('app.current_organization_id', true) = '' AND pg_catalog.current_setting('app.profile_only', true) = '1');

CREATE POLICY documind_runtime_select ON documind.organizations FOR SELECT TO documind_runtime USING (active AND id = (SELECT tenant_id FROM documind.active_actor()));

CREATE POLICY documind_runtime_select ON documind.memberships FOR SELECT TO documind_runtime USING (active AND organization_id = (SELECT tenant_id FROM documind.active_actor()) AND id = (SELECT member_id FROM documind.active_actor()));

CREATE POLICY documind_runtime_select ON documind.document_permissions FOR SELECT TO documind_runtime, documind_reader USING (organization_id = (SELECT tenant_id FROM documind.active_actor()) AND (member_id = (SELECT member_id FROM documind.active_actor()) OR (SELECT member_role FROM documind.active_actor()) IN ('kb_admin', 'org_admin')));

CREATE POLICY documind_runtime_select ON documind.documents FOR SELECT TO documind_runtime, documind_reader USING (active AND organization_id = (SELECT tenant_id FROM documind.active_actor()) AND ((SELECT member_role FROM documind.active_actor()) IN ('kb_admin', 'org_admin') OR EXISTS (
        SELECT FROM documind.document_permissions AS g
        WHERE (g.organization_id, g.document_id) = (documents.organization_id, documents.id)
          AND g.member_id = (SELECT member_id FROM documind.active_actor()) AND g.permission IN ('read','write'))));

CREATE POLICY documind_runtime_select ON documind.document_versions FOR SELECT TO documind_runtime, documind_reader USING (active AND status = 'indexed' AND EXISTS (
        SELECT FROM documind.documents AS d
        WHERE (d.organization_id, d.id) = (document_versions.organization_id, document_versions.document_id)));

CREATE POLICY documind_runtime_select ON documind.document_chunks FOR SELECT TO documind_runtime, documind_reader USING (EXISTS (SELECT FROM documind.document_versions AS v
        WHERE (v.organization_id, v.id) = (document_chunks.organization_id, document_chunks.version_id)));

CREATE POLICY documind_runtime_select ON documind.ingestion_jobs FOR SELECT TO documind_runtime USING (organization_id = (SELECT tenant_id FROM documind.active_actor()) AND (SELECT member_role FROM documind.active_actor()) IN ('kb_admin', 'org_admin'));

CREATE POLICY documind_runtime_select ON documind.conversations FOR SELECT TO documind_runtime, documind_reader USING (active AND organization_id = (SELECT tenant_id FROM documind.active_actor()) AND owner_id = (SELECT member_id FROM documind.active_actor()));

CREATE POLICY documind_reader_select ON documind.messages FOR SELECT TO documind_reader USING (role = 'assistant' AND EXISTS (SELECT FROM documind.conversations AS c
    WHERE (c.organization_id, c.id) = (messages.organization_id, messages.conversation_id)));

CREATE POLICY documind_reader_select ON documind.citations FOR SELECT TO documind_reader USING (EXISTS (SELECT FROM documind.messages AS m
        WHERE (m.organization_id, m.id) = (citations.organization_id, citations.message_id)));

CREATE POLICY documind_runtime_select ON documind.messages FOR SELECT TO documind_runtime USING (EXISTS (SELECT FROM documind.conversations AS c
    WHERE (c.organization_id, c.id) = (messages.organization_id, messages.conversation_id)) AND (role = 'user' OR
        (role = 'assistant' AND documind.readable_answer(id))));

CREATE POLICY documind_runtime_select ON documind.citations FOR SELECT TO documind_runtime USING (EXISTS (SELECT FROM documind.messages AS m
        WHERE (m.organization_id, m.id) = (citations.organization_id, citations.message_id)
          AND m.role = 'assistant'));

CREATE POLICY documind_runtime_select ON documind.feedback FOR SELECT TO documind_runtime USING (member_id = (SELECT member_id FROM documind.active_actor()) AND EXISTS (
        SELECT FROM documind.messages AS m
        WHERE (m.organization_id, m.id) = (feedback.organization_id, feedback.message_id)
          AND m.role = 'assistant'));

CREATE POLICY documind_runtime_select ON documind.audit_logs FOR SELECT TO documind_runtime USING (organization_id = (SELECT tenant_id FROM documind.active_actor()) AND (SELECT member_role FROM documind.active_actor()) = 'org_admin');

CREATE POLICY documind_commands_select ON documind.profiles FOR SELECT TO documind_commands USING (active);

CREATE POLICY documind_commands_update ON documind.profiles FOR UPDATE TO documind_commands USING (active) WITH CHECK (false);

CREATE POLICY documind_commands_select ON documind.organizations FOR SELECT TO documind_commands USING (active AND id::text = pg_catalog.current_setting('app.current_organization_id', true));

CREATE POLICY documind_commands_update ON documind.organizations FOR UPDATE TO documind_commands USING (active AND id::text = pg_catalog.current_setting('app.current_organization_id', true)) WITH CHECK (false);

CREATE POLICY documind_commands_select ON documind.memberships FOR SELECT TO documind_commands USING (organization_id::text = pg_catalog.current_setting('app.current_organization_id', true) AND organization_id <> '00000000-0000-0000-0000-000000000000');

CREATE POLICY documind_commands_insert ON documind.memberships FOR INSERT TO documind_commands WITH CHECK (organization_id::text = pg_catalog.current_setting('app.current_organization_id', true) AND organization_id <> '00000000-0000-0000-0000-000000000000' AND active AND profile_id::text <> pg_catalog.current_setting('app.current_profile_id', true));

CREATE POLICY documind_commands_update ON documind.memberships FOR UPDATE TO documind_commands USING (organization_id::text = pg_catalog.current_setting('app.current_organization_id', true) AND organization_id <> '00000000-0000-0000-0000-000000000000' AND active) WITH CHECK (organization_id::text = pg_catalog.current_setting('app.current_organization_id', true) AND organization_id <> '00000000-0000-0000-0000-000000000000');

CREATE POLICY documind_commands_select ON documind.document_permissions FOR SELECT TO documind_commands USING (organization_id::text = pg_catalog.current_setting('app.current_organization_id', true) AND organization_id <> '00000000-0000-0000-0000-000000000000');

CREATE POLICY documind_commands_delete ON documind.document_permissions FOR DELETE TO documind_commands USING (organization_id::text = pg_catalog.current_setting('app.current_organization_id', true) AND organization_id <> '00000000-0000-0000-0000-000000000000');

CREATE POLICY documind_commands_insert ON documind.audit_logs FOR INSERT TO documind_commands WITH CHECK (organization_id::text = pg_catalog.current_setting('app.current_organization_id', true) AND organization_id <> '00000000-0000-0000-0000-000000000000' AND ((event = 'authorization.denied' AND outcome = 'denied'
          AND actor_id = (SELECT member_id FROM documind.active_actor())) OR (outcome = 'success'
        AND event IN ('membership.added','membership.removed','membership.role_changed')))
        AND EXISTS (SELECT FROM documind.memberships AS m
          WHERE (m.organization_id, m.id) = (audit_logs.organization_id, audit_logs.actor_id)
            AND m.profile_id::text = pg_catalog.current_setting('app.current_profile_id', true)));

UPDATE documind.alembic_version SET version_num='0002' WHERE documind.alembic_version.version_num = '0001';

COMMIT;
