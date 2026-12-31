from uuid import UUID

from sqlalchemy import CheckConstraint, Index, Text, UniqueConstraint, and_
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .document import Document
from .membership import Membership


class DocumentPermission(TenantBase):
    __tablename__ = "document_permissions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("document_id", "documents"),
        tenant_fk("member_id", "memberships"),
        UniqueConstraint("organization_id", "document_id", "member_id"),
        CheckConstraint("permission IN ('read', 'write')", name="permission"),
        Index(None, "organization_id", "member_id"),
    )

    document_id: Mapped[UUID] = mapped_column()
    member_id: Mapped[UUID] = mapped_column()
    permission: Mapped[str] = mapped_column(Text)

    document: Mapped[Document] = relationship(
        primaryjoin=lambda: and_(
            DocumentPermission.organization_id == Document.organization_id,
            foreign(DocumentPermission.document_id) == Document.id,
        )
    )
    member: Mapped[Membership] = relationship(
        primaryjoin=lambda: and_(
            DocumentPermission.organization_id == Membership.organization_id,
            foreign(DocumentPermission.member_id) == Membership.id,
        )
    )
