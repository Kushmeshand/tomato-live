from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
)
from app.models.enums import OrderStatus, UserRole
from app.models.mixins import utc_now
from app.models.order import Order
from app.models.rider import Rider
from app.models.user import User
from app.repositories.customer_repository import CustomerRepository
from app.repositories.idempotency_repository import IdempotencyRepository
from app.repositories.order_repository import OrderRepository
from app.repositories.restaurant_repository import RestaurantRepository
from app.schemas.order import (
    CreateOrderRequest,
    OrderItemResponse,
    OrderResponse,
    RiderTrackingInfo,
    UpdateOrderStatusRequest,
)
from app.services.dispatch_service import DispatchService
from app.services.eta_service import ETAService
from app.services.location_service import LocationService
from app.services.order_state_machine import validate_public_transition
from app.services.tracking_events import publish_tracking_event

CREATE_ORDER_ENDPOINT = "POST /api/orders"
TWO_PLACES = Decimal("0.01")


def compute_request_hash(payload: CreateOrderRequest) -> str:
    """Compute a deterministic SHA-256 hash of the canonical order creation payload."""
    canonical_items = sorted(
        (
            {"menu_item_id": item.menu_item_id.strip(), "quantity": item.quantity}
            for item in payload.items
        ),
        key=lambda x: (x["menu_item_id"], x["quantity"]),
    )
    canonical_payload = {
        "restaurant_id": str(payload.restaurant_id),
        "items": canonical_items,
        "delivery_address": payload.delivery_address.strip(),
        "delivery_latitude": round(payload.delivery_latitude, 6),
        "delivery_longitude": round(payload.delivery_longitude, 6),
        "notes": payload.notes.strip() if payload.notes else None,
    }
    encoded = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def serialize_order(order: Order) -> OrderResponse:
    rider_info: RiderTrackingInfo | None = None
    if order.rider is not None:
        rider_info = RiderTrackingInfo(
            id=order.rider.id,
            is_online=order.rider.is_online,
            last_seen=order.rider.last_seen,
            current_latitude=order.rider.current_latitude,
            current_longitude=order.rider.current_longitude,
            vehicle_number=order.rider.vehicle_number,
        )

    return OrderResponse(
        id=order.id,
        customer_id=order.customer_id,
        restaurant_id=order.restaurant_id,
        rider_id=order.rider_id,
        status=order.status,
        payment_status=order.payment_status,
        total=Decimal(str(order.total)).quantize(TWO_PLACES),
        currency=order.currency,
        delivery_address=order.delivery_address,
        delivery_latitude=order.delivery_latitude,
        delivery_longitude=order.delivery_longitude,
        notes=order.notes,
        cancellation_reason=order.cancellation_reason,
        items=[
            OrderItemResponse(
                id=item.id,
                menu_item_id=item.menu_item_id,
                item_name=item.item_name,
                unit_price=Decimal(str(item.unit_price)).quantize(TWO_PLACES),
                quantity=item.quantity,
                line_total=Decimal(str(item.line_total)).quantize(TWO_PLACES),
            )
            for item in order.items
        ],
        rider=rider_info,
        placed_at=order.placed_at,
        accepted_at=order.accepted_at,
        ready_at=order.ready_at,
        picked_up_at=order.picked_up_at,
        delivered_at=order.delivered_at,
        cancelled_at=order.cancelled_at,
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


class OrderService:
    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self.session = session
        self.redis = redis
        self.order_repo = OrderRepository(session)
        self.customer_repo = CustomerRepository(session)
        self.restaurant_repo = RestaurantRepository(session)
        self.idempotency_repo = IdempotencyRepository(session)
        self.dispatch_service = DispatchService(session, redis=redis)
        self.location_service = LocationService(session, redis=redis)

    async def create_order(
        self,
        *,
        user: User,
        payload: CreateOrderRequest,
        idempotency_key: str,
    ) -> tuple[OrderResponse, int, bool]:
        """
        Create a new order in PENDING_PAYMENT state with strict idempotency and
        server-side total calculation.

        Returns (order_response, http_status_code, replayed).
        """
        if user.role != UserRole.CUSTOMER:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="Only customers can place orders.",
            )

        cleaned_key = idempotency_key.strip()
        if not cleaned_key or len(cleaned_key) > 128:
            raise ValidationAppError(
                code="INVALID_IDEMPOTENCY_KEY",
                message="Idempotency-Key header must be between 1 and 128 characters.",
            )

        request_hash = compute_request_hash(payload)

        # Fast-path check for an existing idempotency record
        existing_record = await self.idempotency_repo.get(
            user_id=user.id,
            endpoint=CREATE_ORDER_ENDPOINT,
            idempotency_key=cleaned_key,
        )
        if existing_record is not None:
            if existing_record.request_hash != request_hash:
                raise ConflictError(
                    code="IDEMPOTENCY_CONFLICT",
                    message=(
                        "This Idempotency-Key was already used with a different request payload."
                    ),
                )
            replayed_response = OrderResponse.model_validate(existing_record.response_body)
            return replayed_response, existing_record.response_status, True

        # Ensure the authenticated user has a Customer profile
        customer = await self.customer_repo.get_by_user_id(user.id)
        if customer is None:
            customer = await self.customer_repo.create(user_id=user.id)

        # Validate restaurant exists and is active
        restaurant = await self.restaurant_repo.get_by_id(payload.restaurant_id)
        if restaurant is None:
            raise NotFoundError(
                code="RESTAURANT_NOT_FOUND",
                message=f"Restaurant '{payload.restaurant_id}' was not found.",
            )
        if not restaurant.is_active:
            raise ValidationAppError(
                code="RESTAURANT_INACTIVE",
                message="This restaurant is currently not accepting orders.",
            )

        # Build authoritative menu lookup map from DB (NEVER trust client price or total!)
        menu_by_id: dict[str, dict[str, Any]] = {
            str(entry["id"]): entry for entry in (restaurant.menu or [])
        }

        items_data: list[dict[str, object]] = []
        server_total = Decimal("0.00")

        for req_item in payload.items:
            menu_entry = menu_by_id.get(req_item.menu_item_id.strip())
            if menu_entry is None:
                raise ValidationAppError(
                    code="INVALID_MENU_ITEM",
                    message=(
                        f"Menu item '{req_item.menu_item_id}' does not belong to "
                        f"restaurant '{restaurant.name}'."
                    ),
                )
            if not menu_entry.get("is_available", False):
                raise ValidationAppError(
                    code="MENU_ITEM_UNAVAILABLE",
                    message=f"Menu item '{menu_entry['name']}' is currently unavailable.",
                )

            unit_price = Decimal(str(menu_entry["price"])).quantize(
                TWO_PLACES, rounding=ROUND_HALF_UP
            )
            line_total = (unit_price * req_item.quantity).quantize(
                TWO_PLACES, rounding=ROUND_HALF_UP
            )
            server_total += line_total

            items_data.append(
                {
                    "menu_item_id": str(menu_entry["id"]),
                    "item_name": str(menu_entry["name"]),
                    "unit_price": unit_price,
                    "quantity": req_item.quantity,
                    "line_total": line_total,
                }
            )

        if server_total <= Decimal("0.00"):
            raise ValidationAppError(
                code="INVALID_ORDER_TOTAL",
                message="Calculated order total must be greater than zero.",
            )

        payment_idem_key = f"order:{user.id}:{cleaned_key}"
        expires_at = utc_now() + timedelta(hours=settings.IDEMPOTENCY_KEY_TTL_HOURS)

        try:
            order = await self.order_repo.create_order_with_payment(
                customer_id=customer.id,
                restaurant_id=restaurant.id,
                total=server_total,
                delivery_address=payload.delivery_address.strip(),
                delivery_latitude=payload.delivery_latitude,
                delivery_longitude=payload.delivery_longitude,
                notes=payload.notes.strip() if payload.notes else None,
                items_data=items_data,
                payment_idempotency_key=payment_idem_key,
            )
            loaded_order = await self.order_repo.get_by_id(order.id)
            assert loaded_order is not None

            order_response = serialize_order(loaded_order)
            response_body = order_response.model_dump(mode="json")
            response_status = 201

            await self.idempotency_repo.create(
                user_id=user.id,
                endpoint=CREATE_ORDER_ENDPOINT,
                idempotency_key=cleaned_key,
                request_hash=request_hash,
                response_status=response_status,
                response_body=response_body,
                order_id=order.id,
                expires_at=expires_at,
            )
            await self.session.commit()
            return order_response, response_status, False
        except IntegrityError as exc:
            # Handle concurrent duplicate request race cleanly using the DB unique constraint.
            await self.session.rollback()
            winner = await self.idempotency_repo.get(
                user_id=user.id,
                endpoint=CREATE_ORDER_ENDPOINT,
                idempotency_key=cleaned_key,
            )
            if winner is not None:
                if winner.request_hash != request_hash:
                    raise ConflictError(
                        code="IDEMPOTENCY_CONFLICT",
                        message=(
                            "This Idempotency-Key was already used with a different "
                            "request payload."
                        ),
                    ) from exc
                return OrderResponse.model_validate(winner.response_body), winner.response_status, True
            raise

    async def get_order(self, *, order_id: UUID, actor: User) -> OrderResponse:
        order = await self.order_repo.get_by_id(order_id)
        if order is None:
            raise NotFoundError(
                code="ORDER_NOT_FOUND",
                message=f"Order '{order_id}' was not found.",
            )

        self._assert_can_view_order(order=order, actor=actor)
        response = serialize_order(order)
        # Prefer fresh Redis GEO coordinates/heartbeat for live order tracking.
        if order.rider is not None and response.rider is not None:
            lat, lng, last_seen, is_online = await self.location_service.get_latest_rider_location(
                order.rider
            )
            response.rider.current_latitude = lat
            response.rider.current_longitude = lng
            response.rider.last_seen = last_seen
            response.rider.is_online = is_online
        return response

    async def get_tracking_snapshot(
        self, *, order_id: UUID, actor: User
    ) -> tuple[OrderResponse, float, float]:
        """Strictly authorized snapshot for SSE tracking (customer owner, assigned rider, admin)."""
        order = await self.order_repo.get_by_id(order_id)
        if order is None:
            raise NotFoundError(
                code="ORDER_NOT_FOUND",
                message=f"Order '{order_id}' was not found.",
            )
        allowed = (
            actor.role == UserRole.ADMIN
            or (actor.role == UserRole.CUSTOMER and order.customer and order.customer.user_id == actor.id)
            or (actor.role == UserRole.RIDER and order.rider and order.rider.user_id == actor.id)
        )
        if not allowed:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="Only the owning customer, assigned rider, or admin can track this order.",
            )

        response = serialize_order(order)
        if order.rider is not None and response.rider is not None:
            lat, lng, last_seen, is_online = await self.location_service.get_latest_rider_location(
                order.rider
            )
            response.rider.current_latitude = lat
            response.rider.current_longitude = lng
            response.rider.last_seen = last_seen
            response.rider.is_online = is_online
        return response, order.restaurant.latitude, order.restaurant.longitude

    async def update_order_status(
        self,
        *,
        order_id: UUID,
        payload: UpdateOrderStatusRequest,
        actor: User,
    ) -> OrderResponse:
        order = await self.order_repo.get_by_id(order_id)
        if order is None:
            raise NotFoundError(
                code="ORDER_NOT_FOUND",
                message=f"Order '{order_id}' was not found.",
            )

        rule = validate_public_transition(
            order=order,
            target_status=payload.status,
            actor=actor,
        )

        now = utc_now()
        order.status = payload.status
        if rule.timestamp_field is not None:
            setattr(order, rule.timestamp_field, now)
        if payload.status == OrderStatus.CANCELLED and payload.reason:
            order.cancellation_reason = payload.reason.strip()

        # Transactional Outbox: persist dispatch job atomically with READY status commit.
        # Actual dispatch ALWAYS runs asynchronously in the ARQ worker, never in this HTTP handler.
        if payload.status == OrderStatus.READY and order.rider_id is None:
            await self.dispatch_service.enqueue_dispatch_outbox(
                order_id=order.id,
                attempt=order.dispatch_attempts,
                reason="order_ready",
            )

        # Free rider capacity atomically when an assigned order reaches DELIVERED or CANCELLED.
        if payload.status in {OrderStatus.DELIVERED, OrderStatus.CANCELLED} and order.rider_id:
            rider = (
                await self.session.execute(
                    select(Rider).where(Rider.id == order.rider_id).with_for_update()
                )
            ).scalar_one_or_none()
            if rider is not None and rider.active_order_count > 0:
                rider.active_order_count -= 1

        await self.session.commit()
        refreshed = await self.order_repo.get_by_id(order.id)
        assert refreshed is not None
        response = serialize_order(refreshed)

        # Publish real-time tracking events ONLY AFTER DB commit succeeds!
        rider_lat: float | None = None
        rider_lng: float | None = None
        if refreshed.rider is not None:
            rider_lat, rider_lng, _seen, _online = (
                await self.location_service.get_latest_rider_location(refreshed.rider)
            )
        eta = ETAService().calculate_eta(
            order_status=refreshed.status,
            restaurant_lat=refreshed.restaurant.latitude,
            restaurant_lng=refreshed.restaurant.longitude,
            delivery_lat=refreshed.delivery_latitude,
            delivery_lng=refreshed.delivery_longitude,
            rider_lat=rider_lat,
            rider_lng=rider_lng,
        )
        await publish_tracking_event(
            redis=self.redis,
            order_id=refreshed.id,
            event="status_update",
            data={
                "order_id": str(refreshed.id),
                "status": refreshed.status.value,
                "rider_id": str(refreshed.rider_id) if refreshed.rider_id else None,
                "eta_minutes": eta.eta_minutes,
            },
        )
        await publish_tracking_event(
            redis=self.redis,
            order_id=refreshed.id,
            event="eta_update",
            data={"order_id": str(refreshed.id), **eta.to_dict()},
        )
        return response

    @staticmethod
    def _assert_can_view_order(*, order: Order, actor: User) -> None:
        if actor.role == UserRole.ADMIN:
            return
        if actor.role == UserRole.CUSTOMER and order.customer and order.customer.user_id == actor.id:
            return
        if (
            actor.role == UserRole.RESTAURANT
            and order.restaurant
            and order.restaurant.owner_id == actor.id
        ):
            return
        if actor.role == UserRole.RIDER and order.rider and order.rider.user_id == actor.id:
            return
        raise ForbiddenError(
            code="FORBIDDEN",
            message="You do not have permission to view this order.",
        )
