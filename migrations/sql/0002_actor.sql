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
$actor$;
