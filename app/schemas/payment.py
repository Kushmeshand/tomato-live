from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.enums import PaymentStatus


class PaymentWebhookData(BaseModel):
    order_id: UUID
    amount: Decimal = Field(..., gt=0)
    failure_reason: str | None = Field(default=None, max_length=500)


class PaymentWebhookPayload(BaseModel):
    id: str = Field(..., min_length=1, max_length=128)
    type: str = Field(..., min_length=1, max_length=64)
    data: PaymentWebhookData


class PaymentWebhookResponse(BaseModel):
    status: str
    event_id: str
    order_id: UUID | None = None
    order_status: str | None = None
    payment_status: str | None = None
    message: str


class InitiatePaymentRequest(BaseModel):
    order_id: UUID


class InitiatePaymentResponse(BaseModel):
    payment_id: UUID
    order_id: UUID
    amount: Decimal
    currency: str
    status: PaymentStatus
    provider: str
