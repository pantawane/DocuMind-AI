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
$denial$;
