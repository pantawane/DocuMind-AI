"""Structured logging configuration.

Each log record is emitted as a single JSON object with timestamp, level,
component (logger name) and request ID. Exceptions can contain arbitrary
provider payloads, so only their type is safe to include.
"""

import json
import logging
import re
from datetime import datetime, timezone

from app.observability.tracing import (
    get_error_category,
    get_request_duration_ms,
    get_request_id,
)

_SECRET_PATTERN = re.compile(
    r"(?i)(?:bearer\s+[^\s,\x22\\]+|postgres(?:ql)?(?:\+\w+)?://[^\s\x22\\]+|"
    r"sb_(?:secret|publishable)_[\w.-]+|eyJ[\w-]+\.[\w-]+\.[\w-]+|"
    r"gsk_[A-Za-z0-9_-]+|tvly-[A-Za-z0-9_-]+|pckey-[A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]+)"
)


def redact_secrets(text: str) -> str:
    """Return ``text`` with secret-like tokens replaced by ``[REDACTED]``.

    A single redaction source shared by the structured formatter and the
    security audit service.
    """
    return _SECRET_PATTERN.sub("[REDACTED]", text)


class StructuredFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "component": record.name,
            "request_id": get_request_id(),
            "duration_ms": round(get_request_duration_ms(), 2),
            "error_category": get_error_category(),
            "message": "Operation failed" if record.exc_info else record.getMessage(),
        }
        if record.exc_info and record.exc_info[0]:
            payload["exception_type"] = record.exc_info[0].__name__
        payload["message"] = redact_secrets(payload["message"])
        return json.dumps(payload)


def configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(StructuredFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
