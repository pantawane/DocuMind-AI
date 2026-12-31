"""Centralized FastAPI exception handlers.

Maps :class:`app.core.exceptions.DocuMindError` and unexpected exceptions to
client-safe JSON responses. Logs omit exception messages and tracebacks.
"""

import logging

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from starlette.concurrency import run_in_threadpool

from app.auth.permissions import TenantDenial
from app.core.exceptions import AuthenticationError, AuthorizationError, ConfigurationError, DocuMindError
from app.services.security_audit import AuditEvent, security_audit
from app.observability.tracing import error_category_var

logger = logging.getLogger(__name__)


def unexpected_error(exc: Exception) -> JSONResponse:
    error_category_var.set("unhandled")
    logger.error("Request failed: %s", type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Pydantic errors can include the rejected input, even for forbidden fields.
        if getattr(request.scope.get("route"), "path", None) == "/api/profiles/me":
            return JSONResponse(status_code=422, content={"detail": "Invalid profile request"})
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(DocuMindError)
    async def handle_documind_error(request: Request, exc: DocuMindError) -> JSONResponse:
        # Log the client-safe message and error category; internal_detail is
        # diagnostic and may contain provider responses or credentials, so it
        # is never logged or returned to the client.
        error_category_var.set(exc.error_code)
        if isinstance(exc, AuthenticationError):
            security_audit.record(AuditEvent.SESSION_DENIED)
            return JSONResponse(status_code=401, content={"detail": "Invalid or missing access token"},
                                headers={"WWW-Authenticate": "Bearer"})
        if isinstance(exc, ConfigurationError):
            logger.warning("Service configuration unavailable")
            return JSONResponse(status_code=503, content={"detail": "Service unavailable"})
        if isinstance(exc, AuthorizationError):
            # Request transaction has rolled back. Only a verified membership
            # can authorize a tenant audit write. Keep sync SQL off the loop.
            context = exc.context if isinstance(exc, TenantDenial) else None
            await run_in_threadpool(security_audit.record, AuditEvent.AUTHORIZATION_DENIED, context)
        else:
            logger.warning("Request failed: %s (status=%s)", exc.error_code, exc.status_code)
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message},
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
        return unexpected_error(exc)
