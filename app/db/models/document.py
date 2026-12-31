from uuid import UUID

from sqlalchemy import Index, Text, UniqueConstraint, and_, true
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .membership import Membership


class Document(TenantBase):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("uploaded_by", "memberships"),
        Index(None, "organization_id", "uploaded_by"),
    )

    uploaded_by: Mapped[UUID] = mapped_column()
    filename: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(server_default=true())

    uploader: Mapped[Membership] = relationship(
        primaryjoin=lambda: and_(
            Document.organization_id == Membership.organization_id,
            foreign(Document.uploaded_by) == Membership.id,
        )
    )
