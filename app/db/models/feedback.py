from uuid import UUID

from sqlalchemy import CheckConstraint, Index, SmallInteger, Text, UniqueConstraint, and_
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .membership import Membership
from .message import Message


class Feedback(TenantBase):
    __tablename__ = "feedback"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("message_id", "messages"),
        tenant_fk("member_id", "memberships"),
        UniqueConstraint("organization_id", "message_id", "member_id"),
        CheckConstraint("rating IN (-1, 1)", name="rating"),
        Index(None, "organization_id", "member_id"),
    )

    message_id: Mapped[UUID] = mapped_column()
    member_id: Mapped[UUID] = mapped_column()
    rating: Mapped[int] = mapped_column(SmallInteger)
    note: Mapped[str | None] = mapped_column(Text)

    message: Mapped[Message] = relationship(
        primaryjoin=lambda: and_(
            Feedback.organization_id == Message.organization_id,
            foreign(Feedback.message_id) == Message.id,
        )
    )
    member: Mapped[Membership] = relationship(
        primaryjoin=lambda: and_(
            Feedback.organization_id == Membership.organization_id,
            foreign(Feedback.member_id) == Membership.id,
        )
    )
