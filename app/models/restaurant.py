from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, Float, ForeignKey, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.db.types import JSONVariant
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.models.order import Order
    from app.models.user import User


class Restaurant(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Restaurant entity owning an authoritative server-side menu catalog."""

    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("latitude >= -90 AND latitude <= 90", name="valid_latitude"),
        CheckConstraint("longitude >= -180 AND longitude <= 180", name="valid_longitude"),
    )

    owner_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(220), unique=True, index=True, nullable=False)
    address: Mapped[str] = mapped_column(String(500), nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True, nullable=False)

    # Server-authoritative menu catalog: list of
    # {"id": str, "name": str, "price": str (Decimal), "is_available": bool, "category": str}
    menu: Mapped[list[dict[str, Any]]] = mapped_column(JSONVariant, default=list, nullable=False)

    # Relationships
    owner: Mapped[User] = relationship(back_populates="restaurants")
    orders: Mapped[list[Order]] = relationship(back_populates="restaurant")

    def __repr__(self) -> str:
        return f"<Restaurant id={self.id} name={self.name!r}>"
