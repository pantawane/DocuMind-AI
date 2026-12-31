"""Run the repository's online Alembic path against one guarded cluster."""
from collections import Counter
import os
import warnings

from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from sqlalchemy import Engine, event
from sqlalchemy.exc import SAWarning

from app.db import models  # noqa: F401
from app.db.base import Base
from .local import CA, DB, HERE, HOST, OWNER, PORT, connect, password, require, verify, versions

TABLES = {table.name: table for table in Base.metadata.tables.values()}


def migrate(action, *args, simulate_default_grant=False, **kwargs):
    # Verify the exact DBAPI connection used by env.py before Alembic can issue DDL.
    def guard(connection):
        dbapi = connection.connection.driver_connection
        verify(dbapi, OWNER)
        versions(dbapi)
        if simulate_default_grant:
            require(action is command.upgrade and args == ("0002",)
                    and revision(dbapi) == [("0001",)], "Expected guarded 0002 upgrade")
            # This setting and the rejected migration roll back together.
            dbapi.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA documind "
                          "GRANT EXECUTE ON FUNCTIONS TO anon")
        if action is command.downgrade:
            # Hold the locks through the DDL so no writer can race the empty check.
            dbapi.execute("SET LOCAL lock_timeout = 5000")
            names = ", ".join(f"documind.{name}" for name in sorted(TABLES))
            dbapi.execute(f"LOCK TABLE documind.alembic_version, {names} IN ACCESS EXCLUSIVE MODE")
            source = {"base": "0001", "0001": "0002"}.get(args[0])
            require(source and revision(dbapi) == [(source,)], "Unexpected downgrade source")
            for name in TABLES:
                require(not dbapi.execute(f"SELECT 1 FROM documind.{name} LIMIT 1").fetchone(),
                        "Refusing downgrade with rows in " + name)

    os.environ["MIGRATION_DATABASE_URL"] = (
        f"postgresql+psycopg://{OWNER}:{password(OWNER)}@{HOST}:{PORT}/{DB}"
    )
    os.environ["DB_SSL_ROOT_CERT"] = str(CA)
    event.listen(Engine, "begin", guard)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", SAWarning)
            action(Config(str(HERE.parent / "alembic.ini")), *args, **kwargs)
    finally:
        event.remove(Engine, "begin", guard)
        del os.environ["MIGRATION_DATABASE_URL"], os.environ["DB_SSL_ROOT_CERT"]


def revision(conn):
    return conn.execute("SELECT version_num FROM documind.alembic_version").fetchall()


def tables(conn):
    return dict(conn.execute("""
        SELECT relname, relrowsecurity FROM pg_class
        WHERE relnamespace='documind'::regnamespace AND relkind IN ('r','p')
        ORDER BY relname
    """).fetchall())


def catalog(conn, expected="0002"):
    require(expected in ("0001", "0002"), "Unknown revision")
    actual = tables(conn)
    require(actual.pop("alembic_version", None) is False and revision(conn) == [(expected,)],
            "Unexpected revision")
    require(len(actual) == 13 and actual.keys() == TABLES.keys() and all(actual.values()),
            "Unexpected table inventory or RLS disabled")
    columns = conn.execute("""
        SELECT c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
               a.attgenerated,pg_get_expr(d.adbin,d.adrelid)
          FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
          LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
         WHERE c.relnamespace='documind'::regnamespace AND c.relkind='r'
           AND c.relname <> 'alembic_version' AND a.attnum>0 AND NOT a.attisdropped
         ORDER BY c.relname,a.attnum
    """).fetchall()
    constraints = conn.execute("""
        SELECT r.relname,c.conname,c.contype,cardinality(c.conkey),pg_get_constraintdef(c.oid)
          FROM pg_constraint c JOIN pg_class r ON r.oid=c.conrelid
         WHERE c.connamespace='documind'::regnamespace AND r.relname <> 'alembic_version'
           AND c.contype IN ('p','f','u','c') AND c.convalidated
         ORDER BY r.relname,c.conname
    """).fetchall()
    indexes = conn.execute("""
        SELECT t.relname,i.relname,pg_get_indexdef(i.oid)
          FROM pg_index x JOIN pg_class t ON t.oid=x.indrelid
          JOIN pg_class i ON i.oid=x.indexrelid
         WHERE t.relnamespace='documind'::regnamespace AND x.indisvalid AND x.indisready
           AND NOT EXISTS (SELECT FROM pg_constraint c WHERE c.conindid=i.oid
                           AND c.contype IN ('p','u'))
         ORDER BY t.relname,i.relname
    """).fetchall()
    require(len(columns) == 95 and {(t, n, required) for t, n, _, required, *_ in columns} ==
            {(t.name, c.name, not c.nullable) for t in TABLES.values() for c in t.columns},
            "Column inventory differs from ORM")
    require(Counter(c[2] for c in constraints) == dict(p=13, f=25, u=20, c=19)
            and sum(c[2:4] == ("f", 2) for c in constraints) == 13
            and {(t, n) for t, n, *_ in constraints} ==
            {(t.name, c.name) for t in TABLES.values() for c in t.constraints},
            "Constraint inventory differs from ORM")
    require(len(indexes) == 15 and {(t, n) for t, n, _ in indexes} ==
            {(t.name, i.name) for t in TABLES.values() for i in t.indexes},
            "Unexpected explicit indexes")
    count = conn.execute("SELECT count(*) FROM pg_policies WHERE schemaname='documind'").fetchone()
    require(count == ((0,) if expected == "0001" else (30,)), "Unexpected RLS policy count")
    if expected == "0002":
        # Older disposable builds carried the same revision and policy count.
        helpers = conn.execute("""
            SELECT proname, oidvectortypes(proargtypes) FROM pg_proc
            WHERE pronamespace='documind'::regnamespace ORDER BY proname
        """).fetchall()
        require(helpers == [
            ("active_actor", ""), ("manage_member", "text, uuid, text, uuid"),
            ("readable_answer", "uuid"), ("record_denial", "uuid, uuid, integer"),
        ], "Unexpected 0002 helper signatures. Check the disposable lab for schema drift.")
    return columns, constraints, indexes


def inspect():
    with connect() as conn:
        print("PostgreSQL, vector, schema:", versions(conn)[:3])
        inventory = tables(conn)
        print("Revision:", revision(conn) if "alembic_version" in inventory else "uninitialized")
        for name, rls in inventory.items():
            print(name, "RLS", rls)
        if "alembic_version" in inventory and revision(conn):
            columns, constraints, indexes = catalog(conn, revision(conn)[0][0])
            if revision(conn) == [("0002",)]:
                from app.db.security import security_digest
                with conn.transaction():
                    print("Security digest:", security_digest(conn.execute))
            print(len(columns), "columns,", len(indexes), "explicit indexes")
            for table, name, _, _, definition in constraints:
                print(table, name, definition)


def check():
    migrate(command.current, check_heads=True)
    migrate(command.check)
    with connect() as conn:
        snapshot = catalog(conn)
    print("Verified 0002: 13 tables with RLS, 95 columns, 13 PK, 25 FK (13 composite),"
          " 20 unique, 19 checks, 15 explicit indexes")
    return snapshot


def baseline():
    from .runner import baseline_tests

    with connect() as conn:
        snapshot = catalog(conn, "0001")
        require(not conn.execute(
            "SELECT FROM pg_proc WHERE pronamespace='documind'::regnamespace"
        ).fetchall(), "Unexpected helper left at 0001")
    require(baseline_tests() == 0, "0001 default-deny regression")
    return snapshot


def reject_unsafe_defaults():
    try:
        migrate(command.upgrade, "0002", simulate_default_grant=True)
    except CommandError as exc:
        original = getattr(exc.__context__, "orig", None)
        reason = getattr(getattr(original, "diag", None), "message_primary", None)
        require(reason == "Unexpected default function grant", "Unexpected migration rejection")
        print("Unsafe default function grant rejected")
    else:
        raise AssertionError("Unsafe default grant accepted")


def reject_unsafe_memberships():
    """Exercise the actual preflight under the migration role at 0001."""
    import psycopg
    from .local import ADMIN

    preflight = (HERE.parent / "migrations/sql/0002_preflight.sql").read_text("utf8")
    with connect(ADMIN) as conn:
        require(revision(conn) == [("0001",)], "Expected 0001")
        for option in ("INHERIT TRUE", "ADMIN TRUE", "SET FALSE"):
            with conn.transaction(force_rollback=True):
                conn.execute(f"GRANT documind_reader TO dm_test_owner WITH {option}")
                conn.execute("SET LOCAL ROLE dm_test_owner")
                try:
                    with conn.transaction():
                        conn.execute(preflight)
                except psycopg.errors.RaiseException as exc:
                    require(exc.diag.message_primary == "Unexpected authority on 0002 role",
                            "Unexpected preflight failure")
                else:
                    raise AssertionError("Unsafe role membership accepted")


def rehearse():
    with connect() as conn:
        original = versions(conn)
        print("PostgreSQL and vector:", original)
        inventory = tables(conn)
        if inventory and inventory.keys() != {"alembic_version"}:
            current = revision(conn)[0][0]
            catalog(conn, current)
            if current == "0002":
                migrate(command.downgrade, "0001")
    migrate(command.upgrade, "0001")
    before = baseline()
    migrate(command.downgrade, "base")
    with connect() as conn:
        require(tables(conn) == {"alembic_version": False} and not revision(conn),
                "Expected only empty revision tracking at base")
        require(versions(conn) == original, "Extension changed during rollback")
        print("Base verified: 0 application tables, empty version table, same vector OID")
    migrate(command.upgrade, "0001")
    reject_unsafe_memberships()
    reject_unsafe_defaults()
    require(before == baseline(), "0001 catalog definitions changed after re-upgrade")
    migrate(command.upgrade, "0002")
    require(before == check(), "Security revision altered schema")
    migrate(command.downgrade, "0001")
    require(before == baseline(), "Rollback failed to restore 0001")
    migrate(command.upgrade, "0002")
    require(before == check(), "Re-upgrade altered schema or indexes")
    with connect() as conn:
        require(versions(conn) == original, "Extension changed during rehearsal")
    print("0001 default-deny rollback and 0002 re-upgrade verified.")
