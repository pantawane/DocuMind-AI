from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, Index, Text, UniqueConstraint, and_, func, text
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .document_version import DocumentVersion


class IngestionJob(TenantBase):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("version_id", "document_versions"),
        CheckConstraint(
            "state IN ('queued', 'running', 'succeeded', 'failed')", name="state"
        ),
        CheckConstraint("attempts >= 0", name="nonnegative_attempts"),
        Index(None, "state", "created_at"),
        Index(None, "organization_id", "version_id"),
        Index(
            "uq_ingestion_jobs_active", "organization_id", "version_id",
            unique=True, postgresql_where=text("state IN ('queued', 'running')"),
        ),
    )

    version_id: Mapped[UUID] = mapped_column()
    state: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    error_code: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())

    version: Mapped[DocumentVersion] = relationship(
        primaryjoin=lambda: and_(
            IngestionJob.organization_id == DocumentVersion.organization_id,
            foreign(IngestionJob.version_id) == DocumentVersion.id,
        )
    )
