from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import CheckConstraint, Float, ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.order import Order
    from app.models.user import User


class Customer(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Customer profile linked 1:1 with a User account."""

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint(
            "default_latitude IS NULL OR (default_latitude >= -90 AND default_latitude <= 90)",
            name="valid_default_latitude",
        ),
        CheckConstraint(
            "default_longitude IS NULL OR (default_longitude >= -180 AND default_longitude <= 180)",
            name="valid_default_longitude",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        index=True,
        nullable=False,
    )
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    default_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    default_latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    default_longitude: Mapped[float | None] = mapped_column(Float, nullable=True)

    # Relationships
    user: Mapped[User] = relationship(back_populates="customer_profile")
    orders: Mapped[list[Order]] = relationship(back_populates="customer")

    def __repr__(self) -> str:
        return f"<Customer id={self.id} user_id={self.user_id}>"
