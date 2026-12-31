from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Text, UniqueConstraint, true
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import TenantBase
from .organization import Organization
from .profile import Profile


class Membership(TenantBase):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("organization_id", "id"),
        UniqueConstraint("organization_id", "profile_id"),
        CheckConstraint("role IN ('employee', 'kb_admin', 'org_admin')", name="role"),
    )

    profile_id: Mapped[UUID] = mapped_column(
        ForeignKey("documind.profiles.id", ondelete="RESTRICT"), index=True
    )
    role: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(server_default=true())

    organization: Mapped[Organization] = relationship()
    profile: Mapped[Profile] = relationship()
