from uuid import UUID

from sqlalchemy import Index, Text, UniqueConstraint, and_, true
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .membership import Membership


class Conversation(TenantBase):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("owner_id", "memberships"),
        Index(None, "organization_id", "owner_id", "created_at"),
    )

    owner_id: Mapped[UUID] = mapped_column()
    title: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(server_default=true())

    owner: Mapped[Membership] = relationship(
        primaryjoin=lambda: and_(
            Conversation.organization_id == Membership.organization_id,
            foreign(Conversation.owner_id) == Membership.id,
        )
    )
