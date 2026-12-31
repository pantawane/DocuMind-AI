"""Membership commands run only through the audited, locking PostgreSQL routine."""

from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.auth.permissions import Permission, Role, TenantDenial, check_permission, denied, hidden
from app.auth.tokens import AuthenticatedPrincipal, ensure_fresh
from app.core.config import get_settings
from app.core.exceptions import AuthorizationError, ValidationError
from app.db.postgres import DatabaseError
from app.observability.tracing import get_request_id
from app.services.authorization import active_membership, membership_context, tenant_transaction


def _command(
    principal: AuthenticatedPrincipal, organization_id: UUID, operation: str,
    target: UUID, role: Role | None,
) -> UUID:
    if not isinstance(target, UUID) or not target.int:
        raise denied()
    request_id = get_request_id()
    with tenant_transaction(principal, organization_id) as session:
        query = active_membership(principal, organization_id)
        actor = membership_context(session.execute(query).one_or_none())
        check_permission(actor, Permission.MANAGE_MEMBERS)
        if operation == "add" and (organization_id, target) not in get_settings().enrollment_approvals:
            # A central operator approves the exact tenant/subject pair before any lookup.
            raise TenantDenial(actor, hidden())
        ensure_fresh(principal)
        try:
            result = session.scalar(text(
                "SELECT documind.manage_member(:operation, :target, :role, :request_id)"
            ), {
                "operation": operation, "target": target,
                "role": role.value if role else None,
                "request_id": UUID(request_id) if request_id else uuid4(),
            })
        except DBAPIError as exc:
            # Only the routine's explicit rejection codes are client-visible.
            # Let session_scope sanitize unexpected failures and roll back.
            state = getattr(exc.orig, "sqlstate", None)
            if state == "DM403":
                raise TenantDenial(actor, denied()) from None
            if state == "DM404":
                raise TenantDenial(actor, hidden()) from None
            if state == "DMLAD":
                raise TenantDenial(actor, AuthorizationError(
                    "An active administrator is required.", "membership.last_admin"
                )) from None
            if state == "DM409":
                raise ValidationError(
                    "Membership already exists.", "membership.exists", status_code=409
                ) from None
            raise
        if not isinstance(result, UUID):
            raise DatabaseError()
        ensure_fresh(principal)  # Roll back if a database lock outlasted the session window.
        return result


def add_member(
    principal: AuthenticatedPrincipal, organization_id: UUID, profile_id: UUID, role: Role,
) -> UUID:
    """Add an existing active profile. Never revive historical memberships."""
    if not isinstance(role, Role):
        raise denied()
    return _command(principal, organization_id, "add", profile_id, role)


def change_member(
    principal: AuthenticatedPrincipal, organization_id: UUID, membership_id: UUID,
    *, role: Role | None,
) -> None:
    """A deliberate role=None removes access while preserving ownership references."""
    if role is not None and not isinstance(role, Role):
        raise denied()
    operation = "remove" if role is None else "change"
    _command(principal, organization_id, operation, membership_id, role)
