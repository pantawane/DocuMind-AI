"""Runtime invariants and a deployment fingerprint for revision 0002."""

import hashlib
import json
import re

from sqlalchemy import URL

from app.core.exceptions import ConfigurationError


def verify_project(url: URL, origin: str, digest: str) -> None:
    match = re.fullmatch(r"https://([a-z0-9]+)[.]supabase[.]co", origin)
    if match and digest and url.database == "postgres":
        project = match[1]
        if (url.host == f"db.{project}.supabase.co" and url.username == "documind_runtime"
                or (url.host or "").endswith(".pooler.supabase.com")
                and url.username == f"documind_runtime.{project}"):
            return
    raise ConfigurationError("Database deployment identity is not configured.")


# The runtime cannot read alembic_version. Check it separately as the owner.
RUNTIME_CHECK = """
AND NOT pg_catalog.has_database_privilege(current_database(), 'CREATE,TEMP')
AND NOT EXISTS (SELECT FROM pg_catalog.pg_auth_members m WHERE m.member = pg_roles.oid)
AND NOT EXISTS (SELECT FROM pg_catalog.pg_namespace n
                WHERE pg_catalog.has_schema_privilege(n.oid, 'CREATE'))
AND (SELECT pg_catalog.pg_get_userbyid(nspowner) =
            CASE WHEN current_database() = 'documind_disposable' THEN 'dm_test_owner'
                 ELSE 'documind_migrator' END
     FROM pg_catalog.pg_namespace WHERE nspname = 'documind')
AND (SELECT count(*) = 13 AND bool_and(c.relowner = n.nspowner
         AND c.relrowsecurity AND pg_catalog.row_security_active(c.oid)
         AND NOT pg_catalog.has_table_privilege(c.oid,
             'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN'))
     FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
     WHERE n.nspname='documind' AND c.relkind='r' AND c.relname <> 'alembic_version')
AND (SELECT count(*) = 4 AND bool_and(p.prosecdef
         AND pg_catalog.has_function_privilege(p.oid, 'EXECUTE')
         AND pg_catalog.pg_get_userbyid(p.proowner) =
             CASE WHEN p.proname IN ('active_actor','readable_answer') THEN 'documind_reader'
                  ELSE 'documind_commands' END)
     FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
     WHERE n.nspname='documind')
"""

# Use names rather than deployment-specific object IDs. Normalize search_path
# before deparsing policies. Include column privileges and helper definitions.
_INVENTORY = """
SELECT tablename, policyname, permissive, roles, cmd, qual, with_check
  FROM pg_catalog.pg_policies WHERE schemaname='documind'
ORDER BY tablename COLLATE "C", policyname COLLATE "C"
"""
_HELPERS = """
SELECT proname, pg_get_userbyid(proowner), pg_get_functiondef(oid),
       has_function_privilege('documind_runtime',oid,'EXECUTE')
FROM pg_proc WHERE pronamespace='documind'::regnamespace ORDER BY proname COLLATE "C"
"""
_GRANTS = """
SELECT c.relname, a.attname, op
FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS op
WHERE c.relnamespace='documind'::regnamespace AND c.relkind='r'
  AND a.attnum>0 AND NOT a.attisdropped
  AND has_column_privilege('documind_runtime',c.oid,a.attnum,op)
ORDER BY c.relname COLLATE "C", a.attname COLLATE "C", op COLLATE "C"
"""


def security_digest(execute) -> str:
    # Called inside a transaction. All application SQL uses qualified names.
    execute("SET LOCAL search_path = pg_catalog")
    inventory = [list(map(tuple, execute(sql).fetchall()))
                 for sql in (_INVENTORY, _HELPERS, _GRANTS)]
    if len(inventory[0]) != 30 or len(inventory[1]) != 4 or not inventory[2]:
        raise ConfigurationError("Incomplete database security inventory.")
    return hashlib.sha256(json.dumps(inventory, sort_keys=True).encode()).hexdigest()
