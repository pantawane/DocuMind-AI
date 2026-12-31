"""Request-ID propagation.

A request ID is generated at API entry and stored in context variables so it
can be included in log records and propagated through LangGraph state without
threading it through every function signature. The same mechanism carries the
live request duration and the current error category for structured logs.
"""

import contextvars
import time
import uuid

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
request_start_var: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "request_start", default=None
)
error_category_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "error_category", default=""
)


def generate_request_id() -> str:
    return uuid.uuid4().hex


def get_request_id() -> str:
    return request_id_var.get("")


def get_request_duration_ms() -> float:
    start = request_start_var.get()
    if start is None:
        return 0.0
    return (time.perf_counter() - start) * 1000


def get_error_category() -> str:
    return error_category_var.get("")


class request_context:
    """Context manager that binds a request ID to the current context."""

    def __init__(self, request_id: str) -> None:
        self._request_id = request_id
        self._token = None

    def __enter__(self):
        self._token = request_id_var.set(self._request_id)
        return self

    def __exit__(self, exc_type, exc, tb):
        request_id_var.reset(self._token)
        return False
