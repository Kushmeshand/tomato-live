from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.enums import OfferStatus, OrderStatus


class RiderLocationRequest(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


class RiderLocationResponse(BaseModel):
    rider_id: UUID
    lat: float
    lng: float
    is_online: bool
    last_seen: datetime
    synced_to_db: bool


class RiderOfferSummary(BaseModel):
    """Exact required contract for GET /api/riders/{id}/offers items."""

    offer_id: UUID
    order_id: UUID


class RiderOffersListResponse(BaseModel):
    """Exact required contract for GET /api/riders/{id}/offers."""

    offers: list[RiderOfferSummary]


class OfferActionResponse(BaseModel):
    offer_id: UUID
    order_id: UUID
    rider_id: UUID
    offer_status: OfferStatus
    order_status: OrderStatus
    active_order_count: int
    capacity: int
    responded_at: datetime | None
