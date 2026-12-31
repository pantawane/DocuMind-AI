"""Only the generated loopback cluster is a valid target."""
from contextlib import contextmanager
import os
from pathlib import Path
import re

import psycopg

HERE = Path(__file__).resolve().parent
STATE = HERE / ".state"
CA = STATE / "ca.crt"
HOST, PORT = "127.0.0.1", 55437
DB = "documind_disposable"
ADMIN, OWNER, RUNTIME = "dm_test_admin", "dm_test_owner", "documind_runtime"


def require(condition, message):
    # Safety gates must survive python -O.
    if not condition:
        raise RuntimeError(message)


def marker():
    value = (STATE / "id").read_text("ascii")
    require(re.fullmatch("[a-f0-9]{32}", value), "Invalid disposable cluster ID")
    return value


def password(role):
    require(role in (ADMIN, OWNER, RUNTIME), "Unexpected login")
    path = STATE / "server/admin" if role == ADMIN else STATE / role
    value = path.read_text("ascii")
    require(re.fullmatch("[a-f0-9]{48}", value), "Invalid test secret")
    return value


def verify(conn, role):
    info = conn.info
    require((info.host, info.hostaddr, info.port, info.dbname, info.user) ==
            (HOST, HOST, PORT, DB, role), "Wrong connection target")
    require(info.get_parameters().get("sslmode") == "verify-full", "TLS verification missing")
    row = conn.execute("""
        SELECT current_database(), current_user, session_user,
               current_setting('cluster_name'), inet_server_port(), ssl
          FROM pg_catalog.pg_stat_ssl WHERE pid = pg_backend_pid()
    """).fetchone()
    require(row == (DB, role, role, "dm_" + marker(), 5432, True),
            "Wrong database, role, TLS or disposable cluster ID")


@contextmanager
def connect(role=OWNER):
    require(not any(k.startswith("PG") for k in os.environ), "Run python -m integration")
    with psycopg.connect(host=HOST, port=PORT, dbname=DB, user=role, password=password(role),
                         connect_timeout=5, sslmode="verify-full", sslrootcert=str(CA),
                         gssencmode="disable", autocommit=True) as conn:
        verify(conn, role)
        conn.execute("SET statement_timeout = 15000")
        conn.execute("SET lock_timeout = 10000")
        conn.execute("SET search_path = pg_catalog, documind")
        yield conn


def bootstrap():
    from psycopg import sql

    with connect(ADMIN) as conn, conn.transaction():
        for role in (OWNER, RUNTIME):
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password(role))))
        conn.execute("""
            REVOKE ALL ON DATABASE documind_disposable FROM PUBLIC;
            REVOKE ALL ON SCHEMA public FROM PUBLIC;
            GRANT CONNECT ON DATABASE documind_disposable TO dm_test_owner, documind_runtime;
            CREATE SCHEMA extensions;
            CREATE EXTENSION vector WITH SCHEMA extensions;
            GRANT USAGE ON SCHEMA extensions TO dm_test_owner, documind_runtime;
            GRANT USAGE ON TYPE extensions.vector TO documind_runtime;
            CREATE ROLE documind_reader NOLOGIN;
            CREATE ROLE documind_commands NOLOGIN;
            GRANT documind_reader, documind_commands TO dm_test_owner WITH INHERIT FALSE, SET TRUE;
            CREATE ROLE anon NOLOGIN;
            CREATE ROLE authenticated NOLOGIN;
            CREATE ROLE service_role NOLOGIN BYPASSRLS;
            CREATE SCHEMA documind AUTHORIZATION dm_test_owner;
            ALTER ROLE dm_test_owner SET search_path = pg_catalog;
            ALTER ROLE documind_runtime SET search_path = pg_catalog;
        """)


def versions(conn):
    row = conn.execute("""
        SELECT current_setting('server_version'), e.extversion, n.nspname, e.oid
        FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace
        WHERE e.extname='vector'
    """).fetchone()
    require(row and row[0].startswith("17.") and row[1:3] == ("0.8.2", "extensions"),
            "Unexpected PostgreSQL or vector installation")
    return row
