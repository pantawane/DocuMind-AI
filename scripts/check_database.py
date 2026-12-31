"""Run with python -m scripts.check_database from an interactive terminal."""

import math
import re
import warnings
from getpass import GetPassWarning, getpass

from sqlalchemy import URL, Connection, Engine

from app.core.config import Settings
from app.db.postgres import build_engine


def prompt_engine() -> tuple[Engine, str]:
    host = input("Database host: ").strip()
    port = int(input("Port [5432]: ").strip() or "5432")
    database = input("Database name [postgres]: ").strip() or "postgres"
    username = input("Username: ").strip()
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)  # Never fall back to echo.
        password = getpass("Password: ")
    cert = input("SSL root certificate path: ").strip().strip('"')
    url = URL.create(
        "postgresql+psycopg", username=username, password=password,
        host=host, port=port, database=database,
    )
    # Use only declared defaults and the prompted path. Skip BaseSettings sources.
    settings = Settings.model_construct(db_ssl_root_cert=cert)
    return build_engine(url, settings, probe=True), database


class CheckFailed(Exception):
    """Only fixed diagnostic labels may be exposed."""


def check(label: str, passed: bool, detail: str = "") -> None:
    if not passed:
        raise CheckFailed(label)
    print(f"PASS  {label} {detail}".rstrip())


def verify(connection: Connection, database: str) -> None:
    sql = connection.exec_driver_sql
    check("Read-only transaction", sql("SHOW transaction_read_only").scalar_one() == "on")
    check("SELECT 1", sql("SELECT 1").scalar_one() == 1)
    version = sql("SHOW server_version_num").scalar_one()
    check("PostgreSQL server version", str(version).isdigit(), str(version))
    check("Current database", sql("SELECT current_database()").scalar_one() == database)
    check("Current role", bool(sql("SELECT current_user").scalar_one()))

    row = sql(
        "SELECT e.extversion, n.nspname FROM pg_catalog.pg_extension AS e "
        "JOIN pg_catalog.pg_namespace AS n ON n.oid = e.extnamespace "
        "WHERE e.extname = 'vector'"
    ).one_or_none()
    check("pgvector installed", row is not None)
    version, schema = row
    check("pgvector version", bool(re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", version)), version)
    check("Extension schema", bool(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", schema)), schema)
    namespace = connection.dialect.identifier_preparer.quote_identifier(schema)
    distance = sql(
        f"SELECT '[1,0]'::{namespace}.vector OPERATOR({namespace}.<=>) "
        f"'[1,0]'::{namespace}.vector"
    ).scalar_one()
    check("Cosine distance", math.isclose(distance, 0.0, abs_tol=1e-7), "0")


def main() -> int:
    stage = "Connection details or CA file"
    try:
        engine, database = prompt_engine()
        try:
            stage = "Connection (check hostname, TLS and login)"
            with engine.connect() as connection:
                try:
                    stage = "Read-only transaction or verification query"
                    connection.begin()
                    verify(connection, database)
                finally:
                    connection.rollback()
        finally:
            engine.dispose()
    except CheckFailed as failure:
        print(f"FAIL  {failure}")
        return 1
    except (Exception, KeyboardInterrupt):
        print(f"FAIL  {stage}")
        return 1
    print("PASS  Rolled back and disposed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
