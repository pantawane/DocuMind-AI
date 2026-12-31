"""Opt-in synchronous PostgreSQL access. Never span model calls with a transaction."""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Lock

import psycopg
from sqlalchemy import URL, Connection, Engine, create_engine, event, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings, get_auth_settings
from app.db.security import RUNTIME_CHECK, security_digest, verify_project
from app.core.exceptions import ConfigurationError, DocuMindError


class DatabaseError(DocuMindError):
    def __init__(self) -> None:
        super().__init__("PostgreSQL operation failed.", "database.error", status_code=503)


def build_engine(
    url: URL, settings: Settings, *, probe: bool = False, unpooled: bool = False
) -> Engine:
    """Keep the real URL out of SQLAlchemy repr, pool logs and driver errors."""
    cert = Path(settings.db_ssl_root_cert)
    if not cert.is_file():
        raise ConfigurationError("DB_SSL_ROOT_CERT must point to a trusted CA file.")
    if (
        url.drivername not in {"postgresql", "postgresql+psycopg"}
        or url.query
        or not all((url.username, url.password, url.host, url.database))
        or url.host.startswith("@")
        or any(ch in url.host for ch in "/\\,")
        or not 1 <= (url.port if url.port is not None else 5432) <= 65535
    ):
        raise ConfigurationError("Expected a PostgreSQL login URL without query options.")

    production = settings.app_env.lower() in {"production", "prod"}
    if production and not (probe or unpooled):
        verify_project(url, get_auth_settings().supabase_project_url, settings.db_security_digest)

    def connect() -> psycopg.Connection:
        try:
            return psycopg.connect(
                **url.translate_connect_args(username="user", database="dbname"),
                sslmode="verify-full",
                sslrootcert=str(cert.resolve()),
                gssencmode="disable",
                connect_timeout=settings.db_connect_timeout,
            )
        except Exception:
            raise DatabaseError() from None

    pool = {"poolclass": NullPool} if probe or unpooled else {
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_timeout": settings.db_pool_timeout,
        "pool_recycle": settings.db_pool_recycle,
        "pool_pre_ping": True,
    }
    engine = create_engine(
        "postgresql+psycopg://", creator=connect, echo=False, hide_parameters=True, **pool
    )

    # Transaction-local settings also work with session poolers that reject
    # arbitrary startup options. The probe sets READ ONLY before its first query.
    @event.listens_for(engine, "begin")
    def configure_transaction(connection: Connection) -> None:
        if probe:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
        elif not unpooled:
            # Shadow even a stale session-level setting on a reused runtime connection.
            allowed = connection.exec_driver_sql(
                "SELECT current_user = 'documind_runtime' AND session_user = current_user "
                "AND pg_catalog.current_setting('transaction_isolation') = 'read committed' "
                "AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication) "
                + RUNTIME_CHECK + ", "
                "pg_catalog.set_config('app.current_profile_id', '', true), "
                "pg_catalog.set_config('app.current_organization_id', '', true), "
                "pg_catalog.set_config('app.profile_only', '', true) "
                "FROM pg_catalog.pg_roles WHERE rolname = current_user"
            ).scalar_one()
            if allowed is not True:
                raise DatabaseError()
        connection.exec_driver_sql(
            f"SET LOCAL statement_timeout = {settings.db_statement_timeout_ms}"
        )
        if production and not (probe or unpooled):
            if security_digest(connection.exec_driver_sql) != settings.db_security_digest:
                raise DatabaseError()

    return engine


_lock = Lock()
_engine: Engine | None = None


def get_engine() -> Engine:
    global _engine
    with _lock:
        if _engine is None:
            settings = get_settings()
            secret = settings.database_url
            if not secret or not secret.get_secret_value().strip():
                raise ConfigurationError("DATABASE_URL is required for PostgreSQL access.")
            try:
                url = make_url(secret.get_secret_value())
                _engine = build_engine(url, settings)
            except ConfigurationError:
                raise
            except Exception:
                raise ConfigurationError("Invalid PostgreSQL configuration.") from None
        return _engine


def dispose_engine() -> None:
    global _engine
    with _lock:
        engine, _engine = _engine, None
    if engine is not None:
        engine.dispose()


_session_factory = sessionmaker(expire_on_commit=False)


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    """Commit on success, roll back on failure and always close the session."""
    try:
        with _session_factory(bind=get_engine()) as session:
            with session.begin():
                yield session
    except (SQLAlchemyError, psycopg.Error):
        raise DatabaseError() from None


def get_db_session() -> Generator[Session, None, None]:
    """FastAPI dependency for short, database-only operations."""
    with session_scope() as session:
        yield session
