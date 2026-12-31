"""SQLite connection management for the audit database.

Provides a connection factory and the audit table initialization helper.
"""

import sqlite3

from app.core.config import get_settings

settings = get_settings()

CREATE_QUERY_AUDIT_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS query_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    question TEXT NOT NULL,
    source_used TEXT NOT NULL,
    trace_json TEXT NOT NULL
)
"""


def get_connection() -> sqlite3.Connection:
    """Open a SQLite connection to the audit database.

    WAL journaling is intentionally not enabled: a PostgreSQL migration is
    scheduled for Phase 3, so SQLite is kept in its default journal mode.
    """
    con = sqlite3.connect(settings.audit_db_path)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    """Create the audit table if it does not already exist."""
    con = get_connection()
    try:
        con.execute(CREATE_QUERY_AUDIT_TABLE_SQL)
        con.commit()
    finally:
        con.close()
