from typing import Any
from uuid import UUID

from pgvector.sqlalchemy import VECTOR
from sqlalchemy import CheckConstraint, Computed, Index, Text, UniqueConstraint, and_
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .document_version import DocumentVersion


class ExtensionVector(VECTOR):
    """Resolve pgvector without depending on the connection's search_path."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "extensions." + super().get_col_spec(**kw).lower()


class DocumentChunk(TenantBase):
    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("version_id", "document_versions"),
        UniqueConstraint("organization_id", "version_id", "position"),
        CheckConstraint("position >= 0", name="nonnegative_position"),
        CheckConstraint("page >= 1", name="positive_page"),
        Index(None, "search", postgresql_using="gin"),
    )

    version_id: Mapped[UUID] = mapped_column()
    position: Mapped[int] = mapped_column()
    body: Mapped[str] = mapped_column(Text)
    page: Mapped[int | None] = mapped_column()
    section: Mapped[str | None] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(ExtensionVector(384))
    model: Mapped[str] = mapped_column(Text)
    revision: Mapped[str] = mapped_column(Text)
    search: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english'::regconfig, body)", persisted=True)
    )

    version: Mapped[DocumentVersion] = relationship(
        primaryjoin=lambda: and_(
            DocumentChunk.organization_id == DocumentVersion.organization_id,
            foreign(DocumentChunk.version_id) == DocumentVersion.id,
        )
    )
