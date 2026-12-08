import uuid
from datetime import date

from sqlalchemy import BigInteger, Date, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, TimestampMixin, UUIDv7Mixin


class UsageDaily(UUIDv7Mixin, TimestampMixin, Base):
    """Tenant-scoped daily usage rollup bucket (optionally attributed to an API key)."""

    __tablename__ = "usage_daily"
    __table_args__ = (
        UniqueConstraint(
            "org_id",
            "day",
            "metric",
            "api_key_id",
            name="uq_usage_daily_bucket",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_usage_daily_org_id_day", "org_id", text("day DESC")),
        Index("ix_usage_daily_api_key_id", "api_key_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    day: Mapped[date] = mapped_column(Date(), nullable=False)
    metric: Mapped[str] = mapped_column(String(64), nullable=False)
    count: Mapped[int] = mapped_column(
        BigInteger,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("api_keys.id", ondelete="SET NULL"),
        nullable=True,
    )
