"""SQLAlchemy ORM models registered on Base.metadata for Alembic discovery."""

from app.models.customer import Customer
from app.models.enums import (
    OfferStatus,
    OrderStatus,
    OutboxStatus,
    PaymentStatus,
    UserRole,
    WebhookEventStatus,
)
from app.models.idempotency import IdempotencyRecord
from app.models.order import Order
from app.models.order_item import OrderItem
from app.models.outbox_event import OutboxEvent
from app.models.payment import Payment
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.models.user import User
from app.models.webhook_event import WebhookEvent

__all__ = [
    "Customer",
    "IdempotencyRecord",
    "OfferStatus",
    "Order",
    "OrderItem",
    "OrderStatus",
    "OutboxEvent",
    "OutboxStatus",
    "Payment",
    "PaymentStatus",
    "Restaurant",
    "Rider",
    "RiderOffer",
    "User",
    "UserRole",
    "WebhookEvent",
    "WebhookEventStatus",
]
