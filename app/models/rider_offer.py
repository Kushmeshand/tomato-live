from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import (
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.enums import OfferStatus
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.order import Order
    from app.models.rider import Rider


class RiderOffer(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Dispatch offer linking one Order to one Rider with strict single-winner constraints."""

    __tablename__ = "rider_offers"
    __table_args__ = (
        # Physically guarantees at most one ACCEPTED offer per order (PostgreSQL + SQLite).
        Index(
            "uq_rider_offers_one_accepted_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'ACCEPTED'"),
            sqlite_where=text("status = 'ACCEPTED'"),
        ),
        # Prevents multiple concurrent active PENDING offers for the same order.
        Index(
            "uq_rider_offers_one_pending_per_order",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
            sqlite_where=text("status = 'PENDING'"),
        ),
        Index("ix_rider_offers_rider_status_expires", "rider_id", "status", "expires_at"),
        Index("ix_rider_offers_status_expires", "status", "expires_at"),
    )

    order_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("orders.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    rider_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("riders.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    status: Mapped[OfferStatus] = mapped_column(
        Enum(OfferStatus, name="offer_status", native_enum=False, length=32),
        default=OfferStatus.PENDING,
        index=True,
        nullable=False,
    )
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
        nullable=False,
    )
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Relationships
    order: Mapped[Order] = relationship()
    rider: Mapped[Rider] = relationship()

    def __repr__(self) -> str:
        return f"<RiderOffer id={self.id} order_id={self.order_id} rider_id={self.rider_id} status={self.status!r}>"
