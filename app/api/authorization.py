"""FastAPI authorization dependencies for short, database-only decisions."""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request

from app.api.deps import get_authenticated_principal, require_current_session
from app.auth.permissions import (
    DocumentAction, OrganizationContext, Permission, check_permission, denied, hidden,
)
from app.auth.tokens import AuthenticatedPrincipal
from app.db.models import Profile
from app.services import authorization, profiles

Principal = Annotated[AuthenticatedPrincipal, Depends(get_authenticated_principal)]


def _uuid(value: str) -> UUID | None:
    try:
        parsed = UUID(value)
    except ValueError:
        return None
    return parsed if parsed.int and str(parsed) == value.lower() else None


def organization_selector(request: Request) -> UUID:
    values = request.headers.getlist("x-organization-id")
    selected = _uuid(values[0]) if len(values) == 1 else None
    if selected is None:
        raise HTTPException(400, "Expected one valid X-Organization-ID")
    return selected


def resource_id(raw: str) -> UUID:
    value = _uuid(raw)
    if value is None:
        raise hidden()
    return value


def get_active_profile(principal: Principal) -> Profile:
    profile = profiles.get_profile(principal)
    if profile is None:
        raise denied()
    return profile


def get_current_membership(request: Request, principal: Principal) -> OrganizationContext:
    return authorization.current_membership(principal, organization_selector(request))


def require_permission(permission: Permission) -> Callable[..., OrganizationContext]:
    verifier = {
        Permission.CREATE_DOCUMENT: require_current_session,
        Permission.MANAGE_MEMBERS: require_current_session,
        Permission.VIEW_JOBS: get_authenticated_principal,
        Permission.READ_AUDIT: get_authenticated_principal,
    }[permission]

    def dependency(
        request: Request, principal: AuthenticatedPrincipal = Depends(verifier),
    ) -> OrganizationContext:
        context = get_current_membership(request, principal)
        check_permission(context, permission)
        return context

    return dependency


def require_document(action: DocumentAction) -> Callable[..., OrganizationContext]:
    verifier = get_authenticated_principal if action is DocumentAction.READ else require_current_session

    def dependency(
        request: Request, principal: AuthenticatedPrincipal = Depends(verifier),
    ) -> OrganizationContext:
        return authorization.authorize_document(
            principal, organization_selector(request),
            resource_id(str(request.path_params.get("document_id", ""))), action,
        )

    return dependency


def require_owned_conversation(request: Request, principal: Principal) -> OrganizationContext:
    return authorization.authorize_conversation(
        principal, organization_selector(request),
        resource_id(str(request.path_params.get("conversation_id", ""))),
    )
