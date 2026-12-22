from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from app.core.config import settings
from app.models.enums import OfferStatus, OrderStatus, PaymentStatus
from app.models.order import Order
from app.models.rider_offer import RiderOffer


class DelayCategory(StrEnum):
    RESTAURANT_PREPARATION_DELAY = "RESTAURANT_PREPARATION_DELAY"
    NO_RIDER_AVAILABLE = "NO_RIDER_AVAILABLE"
    RIDER_ASSIGNMENT_DELAY = "RIDER_ASSIGNMENT_DELAY"
    RIDER_LOCATION_STALE = "RIDER_LOCATION_STALE"
    DELIVERY_DELAY = "DELIVERY_DELAY"
    PAYMENT_DELAY = "PAYMENT_DELAY"
    UNKNOWN = "UNKNOWN"


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _minutes_since(start: datetime | None, now: datetime) -> float | None:
    s = _utc(start)
    if s is None:
        return None
    return round(max(0.0, (now - s).total_seconds() / 60.0), 1)


@dataclass(frozen=True)
class DelayAnalysis:
    category: DelayCategory
    evidence: list[str]
    explanation: str
    suggested_action: str

    def to_dict(self) -> dict[str, object]:
        return {
            "category": self.category.value,
            "evidence": self.evidence,
            "explanation": self.explanation,
            "suggested_action": self.suggested_action,
        }


def classify_order_delay(
    *,
    order: Order,
    offers: list[RiderOffer],
    rider_last_seen: datetime | None,
    now: datetime,
) -> DelayAnalysis:
    """Classify operational delay strictly from recorded DB/Redis evidence."""
    current = _utc(now) or now
    evidence: list[str] = []

    if order.status in {OrderStatus.DELIVERED, OrderStatus.CANCELLED}:
        return DelayAnalysis(
            category=DelayCategory.UNKNOWN,
            evidence=[f"Order is in terminal status {order.status.value}."],
            explanation=f"No active delay because order is already {order.status.value}.",
            suggested_action="No action required.",
        )

    # 1. Payment delay
    if order.status == OrderStatus.PENDING_PAYMENT:
        mins = _minutes_since(order.created_at, current) or 0.0
        if order.payment_status == PaymentStatus.FAILED or mins >= settings.DELAY_PAYMENT_MINUTES:
            evidence.append(f"Order status is PENDING_PAYMENT with payment_status={order.payment_status.value}.")
            evidence.append(f"Order created {mins} minutes ago.")
            return DelayAnalysis(
                category=DelayCategory.PAYMENT_DELAY,
                evidence=evidence,
                explanation="Payment has not been captured yet, so the order has not been sent to the restaurant.",
                suggested_action="Prompt the customer to retry payment or verify payment gateway status.",
            )

    # 2. Stale rider GPS for an assigned rider
    if order.rider_id is not None and order.status in {OrderStatus.ACCEPTED, OrderStatus.READY, OrderStatus.PICKED_UP}:
        if rider_last_seen is None:
            evidence.append(f"Rider {order.rider_id} is assigned, but no recent GPS heartbeat was recorded.")
            return DelayAnalysis(
                category=DelayCategory.RIDER_LOCATION_STALE,
                evidence=evidence,
                explanation="The assigned rider has no available live location reading.",
                suggested_action="Contact the assigned rider to check app connectivity and GPS permissions.",
            )
        age_sec = max(0.0, (current - (_utc(rider_last_seen) or current)).total_seconds())
        if age_sec > settings.RIDER_OFFLINE_AFTER_SECONDS:
            evidence.append(
                f"Last rider location ping was {int(age_sec)} seconds ago "
                f"(threshold: {settings.RIDER_OFFLINE_AFTER_SECONDS}s)."
            )
            return DelayAnalysis(
                category=DelayCategory.RIDER_LOCATION_STALE,
                evidence=evidence,
                explanation="The assigned rider's GPS signal is stale/offline.",
                suggested_action="Verify rider connectivity or escalate for manual reassignment if unreachable.",
            )

    # 3. Delivery delay after pickup
    if order.status == OrderStatus.PICKED_UP:
        mins = _minutes_since(order.picked_up_at, current) or 0.0
        if mins >= settings.DELAY_DELIVERY_MINUTES:
            evidence.append(f"Order was picked up {mins} minutes ago (threshold: {settings.DELAY_DELIVERY_MINUTES} min).")
            return DelayAnalysis(
                category=DelayCategory.DELIVERY_DELAY,
                evidence=evidence,
                explanation="Delivery transit time has exceeded the configured delivery threshold.",
                suggested_action="Check live tracking coordinates and contact the rider for an ETA update.",
            )

    # 4. Unassigned READY order -> differentiate NO_RIDER_AVAILABLE vs RIDER_ASSIGNMENT_DELAY
    if order.status == OrderStatus.READY and order.rider_id is None:
        ready_mins = _minutes_since(order.ready_at, current) or 0.0
        expired_count = sum(1 for o in offers if o.status == OfferStatus.EXPIRED)
        rejected_count = sum(1 for o in offers if o.status == OfferStatus.REJECTED)
        pending_count = sum(1 for o in offers if o.status == OfferStatus.PENDING)

        if not offers and (order.dispatch_attempts > 0 or ready_mins >= settings.DELAY_ASSIGNMENT_MINUTES):
            evidence.append(f"Order became READY {ready_mins} minutes ago with no rider assigned.")
            evidence.append(f"Recorded dispatch_attempts={order.dispatch_attempts}, offers_created=0.")
            return DelayAnalysis(
                category=DelayCategory.NO_RIDER_AVAILABLE,
                evidence=evidence,
                explanation="No eligible online rider with available capacity was found nearby during dispatch.",
                suggested_action="Expand dispatch search radius or incentivize nearby riders to come online.",
            )

        if expired_count > 0 or rejected_count > 0 or (pending_count > 0 and ready_mins >= settings.DELAY_ASSIGNMENT_MINUTES):
            evidence.append(f"Order READY for {ready_mins} minutes with rider_id=null.")
            evidence.append(
                f"Offer history: total={len(offers)}, pending={pending_count}, "
                f"expired={expired_count}, rejected={rejected_count}."
            )
            return DelayAnalysis(
                category=DelayCategory.RIDER_ASSIGNMENT_DELAY,
                evidence=evidence,
                explanation="Dispatch created rider offer(s), but none has been accepted yet.",
                suggested_action="Monitor ongoing retry offers and escalate to operations if offers continue expiring.",
            )

    # 5. Restaurant preparation delay
    if order.status in {OrderStatus.PLACED, OrderStatus.ACCEPTED}:
        anchor = order.accepted_at or order.placed_at or order.created_at
        mins = _minutes_since(anchor, current) or 0.0
        if mins >= settings.DELAY_PREP_MINUTES:
            evidence.append(
                f"Order has been in {order.status.value} for {mins} minutes "
                f"(threshold: {settings.DELAY_PREP_MINUTES} min)."
            )
            return DelayAnalysis(
                category=DelayCategory.RESTAURANT_PREPARATION_DELAY,
                evidence=evidence,
                explanation="Restaurant preparation/acceptance time has exceeded the expected threshold.",
                suggested_action="Contact the restaurant to confirm preparation progress and update order status.",
            )

    return DelayAnalysis(
        category=DelayCategory.UNKNOWN,
        evidence=[f"Current order status is {order.status.value}; no configured delay threshold is breached."],
        explanation="No operational delay condition could be confirmed from current recorded timestamps.",
        suggested_action="Continue monitoring live tracking updates.",
    )
