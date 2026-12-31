"""Organization roles come exclusively from active database memberships."""

from dataclasses import dataclass
from enum import Enum
from uuid import UUID

from app.core.exceptions import AuthorizationError


class Role(Enum):
    EMPLOYEE = "employee"
    KB_ADMIN = "kb_admin"
    ORG_ADMIN = "org_admin"


class Permission(Enum):
    CREATE_DOCUMENT = "create_document"
    VIEW_JOBS = "view_jobs"
    MANAGE_MEMBERS = "manage_members"
    READ_AUDIT = "read_audit"


class DocumentAction(Enum):
    READ = "read"
    SUBMIT_VERSION = "submit_version"
    RETIRE = "retire"
    MANAGE_GRANTS = "manage_grants"


@dataclass(frozen=True, slots=True)
class OrganizationContext:
    profile_id: UUID
    organization_id: UUID
    membership_id: UUID
    role: Role


_CONTENT_ADMINS = frozenset({Role.KB_ADMIN, Role.ORG_ADMIN})
_ORG_ADMINS = frozenset({Role.ORG_ADMIN})
_ALLOWED = {
    Permission.CREATE_DOCUMENT: _CONTENT_ADMINS,
    Permission.VIEW_JOBS: _CONTENT_ADMINS,
    Permission.MANAGE_MEMBERS: _ORG_ADMINS,
    Permission.READ_AUDIT: _ORG_ADMINS,
}
_DOCUMENT_GRANTS = {
    DocumentAction.READ: frozenset({"read", "write"}),
    DocumentAction.SUBMIT_VERSION: frozenset({"write"}),
    DocumentAction.RETIRE: frozenset(),
    DocumentAction.MANAGE_GRANTS: frozenset(),
}


class TenantDenial(AuthorizationError):
    """Carry verified identity across rollback, never into the response."""

    def __init__(self, context: OrganizationContext, error: AuthorizationError):
        super().__init__(error.message, error.error_code, status_code=error.status_code)
        self.context = context


def denied() -> AuthorizationError:
    return AuthorizationError("Access denied.", "organization.denied")


def hidden() -> AuthorizationError:
    return AuthorizationError("Resource not found.", "resource.hidden", status_code=404)


def check_permission(context: OrganizationContext, permission: Permission) -> None:
    if context.role not in _ALLOWED.get(permission, ()):
        raise TenantDenial(context, denied())


def permits_document(role: Role, action: DocumentAction, grant: str | None) -> bool:
    grants = _DOCUMENT_GRANTS.get(action)
    return grants is not None and (
        role in _CONTENT_ADMINS or (role is Role.EMPLOYEE and grant in grants)
    )
