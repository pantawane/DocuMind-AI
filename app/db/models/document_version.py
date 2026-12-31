from datetime import datetime
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, Index, Text, UniqueConstraint, and_, false, text
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .document import Document


class DocumentVersion(TenantBase):
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("document_id", "documents"),
        UniqueConstraint("organization_id", "document_id", "version_no"),
        UniqueConstraint("organization_id", "object_key"),
        CheckConstraint("version_no > 0", name="positive_version"),
        CheckConstraint("bytes >= 0", name="nonnegative_bytes"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
        CheckConstraint(
            "status IN ('pending', 'indexing', 'indexed', 'failed')", name="status"
        ),
        CheckConstraint("NOT active OR status = 'indexed'", name="active_indexed"),
        Index(None, "organization_id", "document_id", "sha256"),
        Index(
            "uq_document_versions_active", "organization_id", "document_id",
            unique=True, postgresql_where=text("active"),
        ),
    )

    document_id: Mapped[UUID] = mapped_column()
    version_no: Mapped[int] = mapped_column()
    sha256: Mapped[str] = mapped_column(Text)
    object_key: Mapped[str] = mapped_column(Text)
    bytes: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    active: Mapped[bool] = mapped_column(server_default=false())
    indexed_at: Mapped[datetime | None] = mapped_column()

    document: Mapped[Document] = relationship(
        primaryjoin=lambda: and_(
            DocumentVersion.organization_id == Document.organization_id,
            foreign(DocumentVersion.document_id) == Document.id,
        )
    )
