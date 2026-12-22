from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mixins import utc_now
from app.models.order import Order
from app.models.outbox_event import OutboxEvent
from app.models.rider_offer import RiderOffer
from app.repositories.order_repository import OrderRepository
from app.services.delay_service import classify_order_delay
from app.services.eta_service import ETAService
from app.services.location_service import LocationService


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC).isoformat()
    return dt.astimezone(UTC).isoformat()


class SupportTools:
    """Strictly scoped read-only backend tools callable by Gemini or deterministic fallback.

    Every method operates ONLY on a pre-authorized `order_id` — the LLM can never execute
    arbitrary SQL or inspect other customers' orders.
    """

    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self.session = session
        self.redis = redis
        self.order_repo = OrderRepository(session)
        self.location_service = LocationService(session, redis=redis)
        self.eta_service = ETAService()

    async def _load_order(self, order_id: UUID) -> Order | None:
        return await self.order_repo.get_by_id(order_id)

    async def get_order_details(self, order_id: UUID) -> dict[str, Any]:
        order = await self._load_order(order_id)
        if order is None:
            return {"available": False, "reason": "order_not_found"}

        return {
            "available": True,
            "order_id": str(order.id),
            "status": order.status.value,
            "payment_status": order.payment_status.value,
            "total": str(order.total),
            "currency": order.currency,
            "restaurant_name": order.restaurant.name if order.restaurant else None,
            "rider_assigned": order.rider_id is not None,
            "rider_id": str(order.rider_id) if order.rider_id else None,
            "delivery_address": order.delivery_address,
            "cancellation_reason": order.cancellation_reason,
            "items": [
                {"name": item.item_name, "quantity": item.quantity, "line_total": str(item.line_total)}
                for item in order.items
            ],
        }

    async def get_rider_location(self, order_id: UUID) -> dict[str, Any]:
        order = await self._load_order(order_id)
        if order is None:
            return {"available": False, "reason": "order_not_found"}
        if order.rider is None:
            return {"available": False, "reason": "no_rider_assigned"}

        lat, lng, last_seen, is_online = await self.location_service.get_latest_rider_location(
            order.rider
        )
        if lat is None or lng is None:
            return {
                "available": False,
                "rider_id": str(order.rider.id),
                "is_online": is_online,
                "last_seen": _iso(last_seen),
                "reason": "rider_location_unavailable",
            }
        return {
            "available": True,
            "rider_id": str(order.rider.id),
            "lat": lat,
            "lng": lng,
            "is_online": is_online,
            "last_seen": _iso(last_seen),
            "vehicle_number": order.rider.vehicle_number,
        }

    async def get_order_timeline(self, order_id: UUID) -> dict[str, Any]:
        order = await self._load_order(order_id)
        if order is None:
            return {"available": False, "reason": "order_not_found"}

        return {
            "available": True,
            "order_id": str(order.id),
            "current_status": order.status.value,
            "timestamps": {
                "created_at": _iso(order.created_at),
                "placed_at": _iso(order.placed_at),
                "accepted_at": _iso(order.accepted_at),
                "ready_at": _iso(order.ready_at),
                "assigned_at": _iso(order.assigned_at),
                "picked_up_at": _iso(order.picked_up_at),
                "delivered_at": _iso(order.delivered_at),
                "cancelled_at": _iso(order.cancelled_at),
            },
        }

    async def get_dispatch_information(self, order_id: UUID) -> dict[str, Any]:
        order = await self._load_order(order_id)
        if order is None:
            return {"available": False, "reason": "order_not_found"}

        offers = list(
            (
                await self.session.execute(
                    select(RiderOffer)
                    .where(RiderOffer.order_id == order.id)
                    .order_by(RiderOffer.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        outbox_rows = list(
            (
                await self.session.execute(
                    select(OutboxEvent)
                    .where(OutboxEvent.aggregate_id == order.id)
                    .order_by(OutboxEvent.created_at.desc())
                )
            )
            .scalars()
            .all()
        )

        rider_last_seen: datetime | None = None
        if order.rider is not None:
            _lat, _lng, rider_last_seen, _online = (
                await self.location_service.get_latest_rider_location(order.rider)
            )

        delay = classify_order_delay(
            order=order,
            offers=offers,
            rider_last_seen=rider_last_seen,
            now=utc_now(),
        )

        return {
            "available": True,
            "order_id": str(order.id),
            "rider_assigned": order.rider_id is not None,
            "rider_id": str(order.rider_id) if order.rider_id else None,
            "dispatch_attempts": order.dispatch_attempts,
            "offers_summary": {
                "total": len(offers),
                "pending": sum(1 for o in offers if o.status.value == "PENDING"),
                "accepted": sum(1 for o in offers if o.status.value == "ACCEPTED"),
                "rejected": sum(1 for o in offers if o.status.value == "REJECTED"),
                "expired": sum(1 for o in offers if o.status.value == "EXPIRED"),
            },
            "outbox_events": [
                {"event_type": e.event_type, "status": e.status.value, "attempts": e.attempts}
                for e in outbox_rows[:5]
            ],
            "delay_analysis": delay.to_dict(),
        }

    async def calculate_current_eta(self, order_id: UUID) -> dict[str, Any]:
        order = await self._load_order(order_id)
        if order is None:
            return {"available": False, "reason": "order_not_found"}

        rider_lat: float | None = None
        rider_lng: float | None = None
        if order.rider is not None:
            rider_lat, rider_lng, _last_seen, _online = (
                await self.location_service.get_latest_rider_location(order.rider)
            )

        eta = self.eta_service.calculate_eta(
            order_status=order.status,
            restaurant_lat=order.restaurant.latitude,
            restaurant_lng=order.restaurant.longitude,
            delivery_lat=order.delivery_latitude,
            delivery_lng=order.delivery_longitude,
            rider_lat=rider_lat,
            rider_lng=rider_lng,
        )
        return {"available": eta.eta_minutes is not None, **eta.to_dict()}

    async def execute_tool(self, name: str, order_id: UUID) -> dict[str, Any]:
        registry = {
            "get_order_details": self.get_order_details,
            "get_rider_location": self.get_rider_location,
            "get_order_timeline": self.get_order_timeline,
            "get_dispatch_information": self.get_dispatch_information,
            "calculate_current_eta": self.calculate_current_eta,
        }
        fn = registry.get(name)
        if fn is None:
            return {"available": False, "reason": f"unknown_tool:{name}"}
        return await fn(order_id)


GEMINI_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "get_order_details",
        "description": "Fetch authoritative order status, payment status, items, total, and rider assignment from the database.",
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
    {
        "name": "get_rider_location",
        "description": "Fetch the assigned rider's latest live GPS coordinates, online status, and last_seen heartbeat from Redis/DB.",
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
    {
        "name": "get_order_timeline",
        "description": "Fetch recorded lifecycle timestamps (created, placed, accepted, ready, assigned, picked_up, delivered, cancelled).",
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
    {
        "name": "get_dispatch_information",
        "description": "Fetch dispatch attempts, offer history counts, outbox state, and evidence-backed operational delay classification.",
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
    {
        "name": "calculate_current_eta",
        "description": "Compute stage-aware ETA using the Haversine straight-line baseline (never an exact road ETA).",
        "parameters": {"type": "OBJECT", "properties": {}, "required": []},
    },
]
