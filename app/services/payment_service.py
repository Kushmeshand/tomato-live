from __future__ import annotations

import hashlib
import json
import logging
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from pydantic import ValidationError
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ForbiddenError, NotFoundError, ValidationAppError
from app.core.metrics import metrics
from app.core.webhook_security import verify_webhook_signature
from app.models.enums import OrderStatus, PaymentStatus, UserRole, WebhookEventStatus
from app.models.mixins import utc_now
from app.models.order import Order
from app.models.payment import Payment
from app.models.user import User
from app.repositories.order_repository import OrderRepository
from app.repositories.webhook_repository import WebhookRepository
from app.schemas.payment import (
    InitiatePaymentResponse,
    PaymentWebhookPayload,
    PaymentWebhookResponse,
)
from app.services.tracking_events import publish_tracking_event

logger = logging.getLogger("tomato_live.payments")

TWO_PLACES = Decimal("0.01")
SUPPORTED_WEBHOOK_TYPES = frozenset({"payment.succeeded", "payment.failed"})


class PaymentService:
    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self.session = session
        self.redis = redis
        self.order_repo = OrderRepository(session)
        self.webhook_repo = WebhookRepository(session)

    async def initiate_payment(self, *, order_id: UUID, actor: User) -> InitiatePaymentResponse:
        """Return or create the PENDING payment intent for local/sandbox testing."""
        order = await self.order_repo.get_by_id(order_id)
        if order is None:
            raise NotFoundError(code="ORDER_NOT_FOUND", message=f"Order '{order_id}' was not found.")

        if actor.role != UserRole.ADMIN:
            if actor.role != UserRole.CUSTOMER or not order.customer or order.customer.user_id != actor.id:
                raise ForbiddenError(
                    code="FORBIDDEN",
                    message="You can only initiate payment for your own order.",
                )

        if order.status != OrderStatus.PENDING_PAYMENT:
            raise ValidationAppError(
                code="ORDER_NOT_PAYABLE",
                message=f"Order in status '{order.status.value}' cannot initiate payment.",
                status_code=409,
            )

        payment_stmt = (
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.created_at.desc())
            .limit(1)
        )
        result = await self.session.execute(payment_stmt)
        payment = result.scalar_one_or_none()
        if payment is None:
            payment = Payment(
                order_id=order.id,
                provider="mock_razorpay",
                amount=order.total,
                currency=order.currency,
                status=PaymentStatus.PENDING,
            )
            self.session.add(payment)
            await self.session.commit()
            await self.session.refresh(payment)

        return InitiatePaymentResponse(
            payment_id=payment.id,
            order_id=order.id,
            amount=Decimal(str(payment.amount)).quantize(TWO_PLACES),
            currency=payment.currency,
            status=payment.status,
            provider=payment.provider,
        )

    async def process_webhook(
        self,
        *,
        raw_body: bytes,
        signature_header: str | None,
    ) -> PaymentWebhookResponse:
        """Verify HMAC signature on raw bytes, enforce idempotency, and update payment/order."""
        # 1. Verify timestamp freshness & constant-time HMAC-SHA256 on EXACT raw body
        verify_webhook_signature(raw_body=raw_body, signature_header=signature_header)

        # 2. Parse JSON and validate payload schema
        try:
            raw_json = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValidationAppError(
                code="MALFORMED_WEBHOOK_PAYLOAD",
                message="Webhook body must be valid UTF-8 JSON.",
            ) from exc

        try:
            payload = PaymentWebhookPayload.model_validate(raw_json)
        except ValidationError as exc:
            raise ValidationAppError(
                code="MALFORMED_WEBHOOK_PAYLOAD",
                message="Webhook payload failed schema validation.",
            ) from exc

        if payload.type not in SUPPORTED_WEBHOOK_TYPES:
            raise ValidationAppError(
                code="UNSUPPORTED_WEBHOOK_TYPE",
                message=f"Unsupported webhook event type '{payload.type}'.",
            )

        event_id = payload.id.strip()
        payload_hash = hashlib.sha256(raw_body).hexdigest()

        # 3. Fast-path idempotency check
        existing_event = await self.webhook_repo.get_by_event_id(event_id)
        if existing_event is not None:
            return PaymentWebhookResponse(
                status="duplicate",
                event_id=event_id,
                order_id=existing_event.order_id,
                message="Duplicate webhook event ignored; already processed.",
            )

        # 4. Lock the target order row inside the transaction (FOR UPDATE on PostgreSQL)
        order_stmt = select(Order).where(Order.id == payload.data.order_id).with_for_update()
        order_result = await self.session.execute(order_stmt)
        order = order_result.scalar_one_or_none()
        if order is None:
            raise NotFoundError(
                code="ORDER_NOT_FOUND",
                message=f"Order '{payload.data.order_id}' was not found.",
            )

        # 5. Verify exact Decimal payment amount against authoritative server order total
        webhook_amount = Decimal(str(payload.data.amount)).quantize(
            TWO_PLACES, rounding=ROUND_HALF_UP
        )
        expected_amount = Decimal(str(order.total)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        if webhook_amount != expected_amount:
            raise ValidationAppError(
                code="PAYMENT_AMOUNT_MISMATCH",
                message=(
                    f"Payment amount {webhook_amount} does not match order total {expected_amount}."
                ),
            )

        # Load latest payment attempt (locked for update on PostgreSQL)
        pay_stmt = (
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        pay_result = await self.session.execute(pay_stmt)
        payment = pay_result.scalar_one_or_none()

        now = utc_now()
        response_status = "processed"
        processing_note: str | None = None
        message = "Webhook event processed successfully."

        if payload.type == "payment.succeeded":
            if order.status == OrderStatus.CANCELLED:
                # CRITICAL INVARIANT: never revive a CANCELLED order on late payment.
                event_status = WebhookEventStatus.IGNORED
                response_status = "ignored"
                processing_note = "Order already CANCELLED; late payment success ignored."
                message = "Order is already cancelled and was not moved back to PLACED."
            elif order.status != OrderStatus.PENDING_PAYMENT:
                # Order already paid/placed/progressed — safely ignore duplicate state event.
                event_status = WebhookEventStatus.IGNORED
                response_status = "ignored"
                processing_note = f"Order already in status {order.status.value}; no transition applied."
                message = f"Order is already in status {order.status.value}."
            else:
                # Atomic transition: PENDING_PAYMENT -> PLACED + CAPTURED payment
                event_status = WebhookEventStatus.PROCESSED
                order.status = OrderStatus.PLACED
                order.payment_status = PaymentStatus.CAPTURED
                order.placed_at = now
                if payment is None:
                    payment = Payment(
                        order_id=order.id,
                        provider="mock_razorpay",
                        provider_payment_id=event_id,
                        amount=expected_amount,
                        currency=order.currency,
                        status=PaymentStatus.CAPTURED,
                    )
                    self.session.add(payment)
                else:
                    payment.status = PaymentStatus.CAPTURED
                    payment.provider_payment_id = event_id
                    payment.failure_reason = None
                processing_note = "Payment captured; order transitioned PENDING_PAYMENT -> PLACED."
        else:
            # payment.failed: NEVER place or accept an order
            if order.status == OrderStatus.PENDING_PAYMENT:
                event_status = WebhookEventStatus.PROCESSED
                order.payment_status = PaymentStatus.FAILED
                reason = payload.data.failure_reason or "Payment failed at gateway."
                if payment is None:
                    payment = Payment(
                        order_id=order.id,
                        provider="mock_razorpay",
                        provider_payment_id=event_id,
                        amount=expected_amount,
                        currency=order.currency,
                        status=PaymentStatus.FAILED,
                        failure_reason=reason,
                    )
                    self.session.add(payment)
                else:
                    payment.status = PaymentStatus.FAILED
                    payment.failure_reason = reason
                processing_note = "Payment failure recorded; order remains PENDING_PAYMENT."
                message = "Payment failure recorded; order was not placed."
            else:
                event_status = WebhookEventStatus.IGNORED
                response_status = "ignored"
                processing_note = (
                    f"Late payment.failed ignored because order is already {order.status.value}."
                )
                message = f"Payment failure ignored for order in status {order.status.value}."

        try:
            await self.webhook_repo.create(
                event_id=event_id,
                event_type=payload.type,
                order_id=order.id,
                status=event_status,
                payload_hash=payload_hash,
                processing_note=processing_note,
                processed_at=now,
            )
            await self.session.commit()
        except IntegrityError:
            # Concurrent duplicate webhook lost the UNIQUE(event_id) race — roll back safely.
            await self.session.rollback()
            winner = await self.webhook_repo.get_by_event_id(event_id)
            return PaymentWebhookResponse(
                status="duplicate",
                event_id=event_id,
                order_id=winner.order_id if winner else order.id,
                message="Duplicate webhook event ignored; already processed.",
            )

        logger.info(
            "Payment webhook processed",
            extra={
                "event": "payment_webhook_processed",
                "webhook_event_id": event_id,
                "webhook_type": payload.type,
                "order_id": str(order.id),
                "order_status": order.status.value,
                "outcome": response_status,
            },
        )
        metrics.inc(
            "tomato_webhooks_total",
            "Total payment webhooks handled.",
            labels={"type": payload.type, "outcome": response_status},
        )
        # Publish status_update ONLY AFTER DB transaction commit succeeds.
        if response_status == "processed" and payload.type == "payment.succeeded":
            await publish_tracking_event(
                redis=self.redis,
                order_id=order.id,
                event="status_update",
                data={
                    "order_id": str(order.id),
                    "status": order.status.value,
                    "payment_status": order.payment_status.value,
                    "rider_id": str(order.rider_id) if order.rider_id else None,
                    "eta_minutes": None,
                },
            )

        return PaymentWebhookResponse(
            status=response_status,
            event_id=event_id,
            order_id=order.id,
            order_status=order.status.value,
            payment_status=order.payment_status.value,
            message=message,
        )
