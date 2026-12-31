"""Fixed security events only. Successful changes are audited by manage_member."""

import logging
from enum import Enum
from uuid import UUID, uuid4

from sqlalchemy import text

from app.auth.permissions import OrganizationContext
from app.auth.tokens import AuthenticatedPrincipal
from app.observability.tracing import get_request_duration_ms, get_request_id
from app.services.authorization import tenant_transaction

logger = logging.getLogger(__name__)


class AuditEvent(Enum):
    RATE_LIMITED = "auth.rate_limited"
    TOKEN_REJECTED = "auth.token_rejected"
    SESSION_DENIED = "auth.session_denied"
    AUTHORIZATION_DENIED = "authorization.denied"


class SecurityAuditService:
    """Record after rollback. No raw paths, metadata, headers or exception text."""

    def record(self, event: AuditEvent, context: OrganizationContext | None = None) -> None:
        if not isinstance(event, AuditEvent):
            raise ValueError("Invalid security event")
        if context is not None and event is not AuditEvent.AUTHORIZATION_DENIED:
            raise ValueError("Authentication events cannot carry tenant context")

        raw_id = get_request_id()
        try:
            request_id = UUID(raw_id) if raw_id else uuid4()
        except (ValueError, AttributeError, TypeError):
            request_id = uuid4()
        if not request_id.int:
            request_id = uuid4()
        duration = min(2147483647, max(0, round(get_request_duration_ms())))
        outcome = "failure" if event is AuditEvent.TOKEN_REJECTED else "denied"
        fields = (event.value, outcome, request_id.hex, duration)
        if context is None:
            logger.warning("event=%s outcome=%s request_id=%s duration_ms=%s", *fields)
            return

        if not isinstance(context, OrganizationContext) or not all(
            isinstance(value, UUID) and value.int
            for value in (context.profile_id, context.organization_id, context.membership_id)
        ):
            logger.error("Invalid audit context event=%s outcome=%s request_id=%s duration_ms=%s", *fields)
            return

        # This boundary includes commit and connection setup. Preserve the
        # original denial even if the driver raises an unexpected exception.
        try:
            principal = AuthenticatedPrincipal(user_id=context.profile_id)
            with tenant_transaction(principal, context.organization_id) as session:
                written = session.scalar(
                    text("SELECT documind.record_denial(:member, :request, :elapsed)"),
                    {"member": context.membership_id, "request": request_id, "elapsed": duration},
                )
            if written is True:
                return
            reason = "inactive_context"
        except Exception as exc:
            reason = type(exc).__name__
        logger.error(
            "audit write failed event=%s outcome=%s request_id=%s duration_ms=%s reason=%s",
            *fields, reason,
        )


security_audit = SecurityAuditService()
