from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.order import Order
    from app.models.user import User


class Rider(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Delivery rider profile with dispatch capacity, availability, and telemetry state."""

    __tablename__ = "riders"
    __table_args__ = (
        CheckConstraint("capacity > 0", name="positive_capacity"),
        CheckConstraint("active_order_count >= 0", name="non_negative_active_orders"),
        CheckConstraint("active_order_count <= capacity", name="active_within_capacity"),
        CheckConstraint(
            "current_latitude IS NULL OR (current_latitude >= -90 AND current_latitude <= 90)",
            name="valid_current_latitude",
        ),
        CheckConstraint(
            "current_longitude IS NULL OR (current_longitude >= -180 AND current_longitude <= 180)",
            name="valid_current_longitude",
        ),
        Index("ix_riders_online_last_seen", "is_online", "last_seen"),
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    capacity: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    active_order_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_online: Mapped[bool] = mapped_column(Boolean, default=False, index=True, nullable=False)
    last_seen: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=True,
    )
    current_latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    current_longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    vehicle_number: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # Relationships
    user: Mapped[User] = relationship(back_populates="rider_profile")
    orders: Mapped[list[Order]] = relationship(back_populates="rider")

    def __repr__(self) -> str:
        return (
            f"<Rider id={self.id} online={self.is_online} "
            f"active={self.active_order_count}/{self.capacity}>"
        )
