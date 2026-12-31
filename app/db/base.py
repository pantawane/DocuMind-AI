"""PostgreSQL metadata. Import app.db.models to register all application tables."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, ForeignKeyConstraint, MetaData, func
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PG_UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    metadata = MetaData(
        schema="documind",
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        },
    )
    type_annotation_map = {UUID: PG_UUID(as_uuid=True), datetime: TIMESTAMP(timezone=True)}

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TenantBase(Base):
    __abstract__ = True

    organization_id: Mapped[UUID] = mapped_column(
        ForeignKey("documind.organizations.id", ondelete="RESTRICT")
    )


def tenant_fk(column: str, parent: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["organization_id", column],
        [f"documind.{parent}.organization_id", f"documind.{parent}.id"],
        ondelete="RESTRICT",
    )
