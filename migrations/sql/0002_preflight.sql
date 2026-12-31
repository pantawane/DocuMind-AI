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
$check$;
