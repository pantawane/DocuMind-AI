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
$command$;
