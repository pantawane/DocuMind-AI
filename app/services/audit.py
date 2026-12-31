"""SQLite audit write, delegating to the audit repository.

``init_db()`` creates the audit table; ``write_audit()`` records one chat
request. Connection management lives in :mod:`app.db.session`; the persistence
abstraction lives in :mod:`app.repositories.audit_repository`.
"""

from app.core.config import get_settings
from app.db.session import init_db as init_db_schema
from app.repositories.audit_repository import AuditRepository

settings = get_settings()

_repository = AuditRepository()


def init_db() -> None:
    init_db_schema()


def write_audit(question: str, source_used: str, trace: list[str]) -> None:
    _repository.write_audit(question, source_used, trace)
