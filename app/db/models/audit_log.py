from uuid import UUID

from sqlalchemy import CheckConstraint, Index, Text, UniqueConstraint, and_, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from app.db.base import TenantBase, tenant_fk
from .membership import Membership


class AuditLog(TenantBase):
    __tablename__ = "audit_logs"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        tenant_fk("actor_id", "memberships"),
        CheckConstraint("duration_ms >= 0", name="nonnegative_duration"),
        Index(None, "organization_id", "actor_id"),
        Index(None, "organization_id", "created_at"),
        Index(None, "request_id"),
    )

    actor_id: Mapped[UUID | None] = mapped_column()
    request_id: Mapped[UUID] = mapped_column(server_default=func.gen_random_uuid())
    event: Mapped[str] = mapped_column(Text)
    outcome: Mapped[str] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column()
    metadata_: Mapped[dict[str, object]] = mapped_column(
        "metadata", JSONB, server_default=text("'{}'::jsonb")
    )

    actor: Mapped[Membership | None] = relationship(
        primaryjoin=lambda: and_(
            AuditLog.organization_id == Membership.organization_id,
            foreign(AuditLog.actor_id) == Membership.id,
        )
    )
