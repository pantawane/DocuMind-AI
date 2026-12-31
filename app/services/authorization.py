"""Resolve tenant access from one fresh database snapshot per decision."""

from contextlib import contextmanager
from typing import Iterator
from uuid import UUID

from sqlalchemy import Row, Select, and_, select, text
from sqlalchemy.orm import Session

from app.auth.permissions import (
    DocumentAction, OrganizationContext, Role, TenantDenial, denied, hidden, permits_document,
)
from app.auth.tokens import AuthenticatedPrincipal
from app.db.models import Conversation, Document, DocumentPermission, Membership, Organization, Profile
from app.db.postgres import session_scope
from app.services.profiles import verified_subject


@contextmanager
def tenant_transaction(
    principal: AuthenticatedPrincipal, organization_id: UUID,
) -> Iterator[Session]:
    """The bound organization is still only a selector until membership succeeds."""
    subject = verified_subject(principal)
    if not isinstance(organization_id, UUID) or not organization_id.int:
        raise denied()
    with session_scope() as session:
        session.execute(
            text("SELECT set_config('app.current_profile_id', :uid, true), "
                 "set_config('app.current_organization_id', :org, true)"),
            {"uid": str(subject), "org": str(organization_id)},
        )
        yield session


def active_membership(principal: AuthenticatedPrincipal, organization_id: UUID) -> Select:
    return (
        select(Membership.profile_id, Membership.organization_id,
               Membership.id.label("membership_id"), Membership.role)
        .join(Profile, Profile.id == Membership.profile_id)
        .join(Organization, Organization.id == Membership.organization_id)
        .where(Membership.profile_id == verified_subject(principal),
               Membership.organization_id == organization_id,
               Membership.active, Profile.active, Organization.active)
    )


def membership_context(row: Row | None) -> OrganizationContext:
    if row is None:
        raise denied()
    try:
        role = Role(row.role)
    except ValueError:
        raise denied() from None
    return OrganizationContext(row.profile_id, row.organization_id, row.membership_id, role)


def current_membership(
    principal: AuthenticatedPrincipal, organization_id: UUID,
) -> OrganizationContext:
    with tenant_transaction(principal, organization_id) as session:
        query = active_membership(principal, organization_id)
        return membership_context(session.execute(query).one_or_none())


def authorize_document(
    principal: AuthenticatedPrincipal, organization_id: UUID, document_id: UUID,
    action: DocumentAction,
) -> OrganizationContext:
    # Outer joins distinguish a denied tenant from a hidden resource without a
    # second snapshot. The uploader is provenance and confers no permissions.
    query = (
        active_membership(principal, organization_id)
        .outerjoin(Document, and_(Document.organization_id == Membership.organization_id,
                                  Document.id == document_id, Document.active))
        .outerjoin(DocumentPermission, and_(
            DocumentPermission.organization_id == Membership.organization_id,
            DocumentPermission.document_id == Document.id,
            DocumentPermission.member_id == Membership.id,
        ))
        .add_columns(Document.id.label("document_id"), DocumentPermission.permission)
    )
    with tenant_transaction(principal, organization_id) as session:
        row = session.execute(query).one_or_none()
        context = membership_context(row)
        if row.document_id is None or not permits_document(context.role, action, row.permission):
            raise TenantDenial(context, hidden())
        return context


def authorize_conversation(
    principal: AuthenticatedPrincipal, organization_id: UUID, conversation_id: UUID,
) -> OrganizationContext:
    query = (
        active_membership(principal, organization_id)
        .outerjoin(Conversation, and_(
            Conversation.organization_id == Membership.organization_id,
            Conversation.owner_id == Membership.id,
            Conversation.id == conversation_id, Conversation.active,
        ))
        .add_columns(Conversation.id.label("conversation_id"))
    )
    with tenant_transaction(principal, organization_id) as session:
        row = session.execute(query).one_or_none()
        context = membership_context(row)
        if row.conversation_id is None:
            raise TenantDenial(context, hidden())
        return context
