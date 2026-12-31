"""SQLite audit persistence abstraction.

Thin repository over :mod:`app.db.session` so audit writes can be tested with a
stub connection instead of the real audit database.
"""

import json
import sqlite3
from datetime import datetime, timezone

from app.db.session import get_connection


class AuditRepository:
    def __init__(self, get_connection=get_connection) -> None:
        self._get_connection = get_connection

    def write_audit(self, question: str, source_used: str, trace: list[str]) -> None:
        con = self._get_connection()
        try:
            con.execute(
                "INSERT INTO query_audit(created_at, question, source_used, trace_json) VALUES (?, ?, ?, ?)",
                (
                    datetime.now(timezone.utc).isoformat(),
                    question,
                    source_used,
                    json.dumps(trace),
                ),
            )
            con.commit()
        finally:
            con.close()
