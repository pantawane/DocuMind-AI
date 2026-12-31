"""Build a single-use migration engine without loading runtime settings."""

import os

from alembic.util import CommandError
from sqlalchemy import Engine, make_url

from app.core.config import Settings
from app.db.postgres import build_engine

STATEMENT_TIMEOUT_MS = 60_000


def migration_engine() -> Engine:
    value = os.environ.get("MIGRATION_DATABASE_URL")
    if not value or not value.strip():
        raise CommandError("MIGRATION_DATABASE_URL is required for online migrations.")
    try:
        # Bypass BaseSettings sources, including dotenv and the runtime login.
        settings = Settings.model_construct(
            db_ssl_root_cert=os.environ.get("DB_SSL_ROOT_CERT", ""),
            db_connect_timeout=5,
            db_statement_timeout_ms=STATEMENT_TIMEOUT_MS,
        )
        return build_engine(make_url(value), settings, unpooled=True)
    except Exception:
        raise CommandError("Check MIGRATION_DATABASE_URL and DB_SSL_ROOT_CERT.") from None
