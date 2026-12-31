from uuid import UUID

from sqlalchemy import CheckConstraint, Index, Text, UniqueConstraint, and_
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .document_chunk import DocumentChunk
from .message import Message


class Citation(TenantBase):
    __tablename__ = "citations"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("message_id", "messages"),
        tenant_fk("chunk_id", "document_chunks"),
        UniqueConstraint("organization_id", "message_id", "ordinal"),
        CheckConstraint("ordinal > 0", name="positive_ordinal"),
        CheckConstraint("(chunk_id IS NULL) <> (web_url IS NULL)", name="one_source"),
        CheckConstraint(
            "web_url ~* '^https://[^/?#[:space:]]+[^[:space:]]*$'", name="https_url"
        ),
        Index(None, "organization_id", "chunk_id"),
    )

    message_id: Mapped[UUID] = mapped_column()
    ordinal: Mapped[int] = mapped_column()
    chunk_id: Mapped[UUID | None] = mapped_column()
    web_url: Mapped[str | None] = mapped_column(Text)

    message: Mapped[Message] = relationship(
        primaryjoin=lambda: and_(
            Citation.organization_id == Message.organization_id,
            foreign(Citation.message_id) == Message.id,
        )
    )
    chunk: Mapped[DocumentChunk | None] = relationship(
        primaryjoin=lambda: and_(
            Citation.organization_id == DocumentChunk.organization_id,
            foreign(Citation.chunk_id) == DocumentChunk.id,
        )
    )
