from uuid import UUID

from sqlalchemy import CheckConstraint, Text, UniqueConstraint, and_
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .conversation import Conversation


class Message(TenantBase):
    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("conversation_id", "conversations"),
        UniqueConstraint("organization_id", "conversation_id", "sequence_no"),
        CheckConstraint("role IN ('user', 'assistant', 'system')", name="role"),
        CheckConstraint("sequence_no > 0", name="positive_sequence"),
    )

    conversation_id: Mapped[UUID] = mapped_column()
    role: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    sequence_no: Mapped[int] = mapped_column()

    conversation: Mapped[Conversation] = relationship(
        primaryjoin=lambda: and_(
            Message.organization_id == Conversation.organization_id,
            foreign(Message.conversation_id) == Conversation.id,
        )
    )
