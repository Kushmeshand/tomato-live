from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import OrderStatus, PaymentStatus


class OrderItemRequest(BaseModel):
    # Extra fields (e.g. client-supplied price/total) are ignored so the server
    # always computes authoritative pricing from the restaurant menu catalog.
    model_config = ConfigDict(extra="ignore")

    menu_item_id: str = Field(..., min_length=1, max_length=100)
    quantity: int = Field(..., ge=1, le=50)


class CreateOrderRequest(BaseModel):
    # Extra fields (e.g. a tampered client-supplied "total") are intentionally ignored
    # and never trusted. Server calculates the authoritative total from DB prices.
    model_config = ConfigDict(extra="ignore")

    restaurant_id: UUID
    items: list[OrderItemRequest] = Field(..., min_length=1, max_length=50)
    delivery_address: str = Field(..., min_length=5, max_length=500)
    delivery_latitude: float = Field(..., ge=-90, le=90)
    delivery_longitude: float = Field(..., ge=-180, le=180)
    notes: str | None = Field(default=None, max_length=500)


class OrderItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    menu_item_id: str
    item_name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal


class RiderTrackingInfo(BaseModel):
    id: UUID
    is_online: bool
    last_seen: datetime | None
    current_latitude: float | None
    current_longitude: float | None
    vehicle_number: str | None


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: UUID
    restaurant_id: UUID
    rider_id: UUID | None
    status: OrderStatus
    payment_status: PaymentStatus
    total: Decimal
    currency: str
    delivery_address: str
    delivery_latitude: float
    delivery_longitude: float
    notes: str | None
    cancellation_reason: str | None
    items: list[OrderItemResponse]
    rider: RiderTrackingInfo | None = None
    placed_at: datetime | None
    accepted_at: datetime | None
    ready_at: datetime | None
    picked_up_at: datetime | None
    delivered_at: datetime | None
    cancelled_at: datetime | None
    created_at: datetime
    updated_at: datetime


class UpdateOrderStatusRequest(BaseModel):
    status: OrderStatus
    reason: str | None = Field(default=None, max_length=500)
