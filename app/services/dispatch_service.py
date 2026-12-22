from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.core.metrics import metrics
from app.models.enums import OfferStatus, OrderStatus, UserRole
from app.models.mixins import utc_now
from app.models.order import Order
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.models.user import User
from app.repositories.offer_repository import OfferRepository
from app.repositories.outbox_repository import OutboxRepository
from app.repositories.rider_repository import RiderRepository
from app.schemas.rider import OfferActionResponse, RiderOfferSummary
from app.services.location_service import LocationService

logger = logging.getLogger("tomato_live.dispatch")

DISPATCH_EVENT_TYPE = "order.ready_for_dispatch"


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_backoff_seconds(attempt: int) -> int:
    """Bounded exponential backoff for dispatch retries when no riders are available."""
    delay = settings.DISPATCH_RETRY_BASE_SECONDS * (2 ** max(0, attempt))
    return min(delay, settings.DISPATCH_RETRY_MAX_SECONDS)


@dataclass(frozen=True)
class DispatchOutcome:
    order_id: UUID
    action: str  # "offer_created", "already_offered", "skipped", "retry_scheduled"
    offer_id: UUID | None = None
    rider_id: UUID | None = None
    retry_after_seconds: int | None = None
    next_attempt: int | None = None


class DispatchService:
    """Async dispatch engine + concurrency-safe offer acceptance/expiry."""

    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self.session = session
        self.redis = redis
        self.offer_repo = OfferRepository(session)
        self.rider_repo = RiderRepository(session)
        self.outbox_repo = OutboxRepository(session)
        self.location_service = LocationService(session, redis=redis)

    async def enqueue_dispatch_outbox(
        self,
        *,
        order_id: UUID,
        attempt: int,
        reason: str = "order_ready",
    ) -> None:
        """Persist a deduplicated outbox event inside the caller's active transaction."""
        dedupe_key = f"dispatch:{order_id}:attempt:{attempt}"
        existing = await self.outbox_repo.get_by_dedupe_key(dedupe_key)
        if existing is not None:
            return
        await self.outbox_repo.create(
            aggregate_type="order",
            aggregate_id=order_id,
            event_type=DISPATCH_EVENT_TYPE,
            dedupe_key=dedupe_key,
            payload={
                "order_id": str(order_id),
                "attempt": attempt,
                "reason": reason,
            },
        )

    async def list_active_offers_for_rider(
        self,
        *,
        rider_id: UUID,
        actor: User,
    ) -> list[RiderOfferSummary]:
        rider = await self.rider_repo.get_by_id(rider_id)
        if rider is None:
            raise NotFoundError(code="RIDER_NOT_FOUND", message=f"Rider '{rider_id}' was not found.")

        if actor.role != UserRole.ADMIN and (
            actor.role != UserRole.RIDER or rider.user_id != actor.id
        ):
            raise ForbiddenError(
                code="FORBIDDEN",
                message="You can only view offers belonging to your own rider profile.",
            )

        now = utc_now()
        offers = await self.offer_repo.list_active_offers_for_rider(rider.id, now=now)
        return [RiderOfferSummary(offer_id=offer.id, order_id=offer.order_id) for offer in offers]

    async def dispatch_order(
        self,
        *,
        order_id: UUID,
        attempt: int = 0,
        now: datetime | None = None,
    ) -> DispatchOutcome:
        """Find nearest eligible online rider with available capacity and create a 30s offer."""
        current = now or utc_now()
        started_perf = time.perf_counter()

        stmt = (
            select(Order)
            .options(selectinload(Order.restaurant))
            .where(Order.id == order_id)
            .with_for_update()
        )
        result = await self.session.execute(stmt)
        order = result.scalar_one_or_none()
        if order is None:
            return DispatchOutcome(order_id=order_id, action="skipped")

        if order.status != OrderStatus.READY or order.rider_id is not None:
            return DispatchOutcome(order_id=order.id, action="skipped")

        # Never create a second active offer while an unexpired PENDING offer exists.
        existing_pending = await self.offer_repo.get_active_pending_for_order(order.id, now=current)
        if existing_pending is not None:
            return DispatchOutcome(
                order_id=order.id,
                action="already_offered",
                offer_id=existing_pending.id,
                rider_id=existing_pending.rider_id,
            )

        # Clean up any stale pending offer for this order before creating the next one.
        stale_stmt = select(RiderOffer).where(
            RiderOffer.order_id == order.id,
            RiderOffer.status == OfferStatus.PENDING,
            RiderOffer.expires_at <= current,
        )
        stale_offers = list((await self.session.execute(stale_stmt)).scalars().all())
        for stale in stale_offers:
            stale.status = OfferStatus.EXPIRED
            stale.responded_at = current

        # Find nearby online riders via Redis GEO (already filtered for 60s heartbeat freshness).
        nearby = await self.location_service.find_nearby_online_riders(
            latitude=order.restaurant.latitude,
            longitude=order.restaurant.longitude,
            now=current,
        )

        # Exclude riders who already received an offer for this order in earlier attempts.
        already_offered = await self.offer_repo.list_offered_rider_ids_for_order(order.id)
        candidate_ids = [rid for rid, _dist in nearby if rid not in already_offered]
        distance_map = {rid: dist for rid, dist in nearby}

        eligible_rider: Rider | None = None
        if candidate_ids:
            riders_stmt = select(Rider).where(
                Rider.id.in_(candidate_ids),
                Rider.active_order_count < Rider.capacity,
            )
            riders_by_id = {
                r.id: r for r in (await self.session.execute(riders_stmt)).scalars().all()
            }
            # Preserve distance-first ranking; tie-break by lowest active load then rider ID.
            ranked = [riders_by_id[rid] for rid in candidate_ids if rid in riders_by_id]
            ranked.sort(key=lambda r: (distance_map[r.id], r.active_order_count, str(r.id)))
            if ranked:
                eligible_rider = ranked[0]

        if eligible_rider is None:
            next_attempt = max(order.dispatch_attempts, attempt) + 1
            order.dispatch_attempts = next_attempt
            retry_after = compute_backoff_seconds(next_attempt - 1)
            await self.session.commit()
            return DispatchOutcome(
                order_id=order.id,
                action="retry_scheduled",
                retry_after_seconds=retry_after,
                next_attempt=next_attempt,
            )

        expires_at = current + timedelta(seconds=settings.DISPATCH_OFFER_TTL_SECONDS)
        try:
            offer = await self.offer_repo.create(
                order_id=order.id,
                rider_id=eligible_rider.id,
                expires_at=expires_at,
                distance_km=distance_map.get(eligible_rider.id),
            )
            await self.session.commit()
            metrics.inc("tomato_offers_created_total", "Total rider dispatch offers created.")
            latency_ms = round((time.perf_counter() - started_perf) * 1000, 2)
            logger.info(
                "Dispatch offer created",
                extra={
                    "event": "dispatch_offer_created",
                    "order_id": str(order.id),
                    "offer_id": str(offer.id),
                    "rider_id": str(eligible_rider.id),
                    "dispatch_job_id": f"dispatch:{order.id}:attempt:{attempt}",
                    "latency_ms": latency_ms,
                },
            )
            return DispatchOutcome(
                order_id=order.id,
                action="offer_created",
                offer_id=offer.id,
                rider_id=eligible_rider.id,
            )
        except IntegrityError:
            # Partial unique index uq_rider_offers_one_pending_per_order protected us from race.
            await self.session.rollback()
            return DispatchOutcome(order_id=order.id, action="already_offered")

    async def accept_offer(
        self,
        *,
        rider_id: UUID,
        offer_id: UUID,
        actor: User,
        now: datetime | None = None,
    ) -> OfferActionResponse:
        """Atomically accept an offer using strict row-level lock ordering: Order -> Rider -> Offer."""
        current = now or utc_now()

        # Quick ownership check on path rider (does not hold locks yet)
        path_rider = await self.rider_repo.get_by_id(rider_id)
        if path_rider is None:
            raise NotFoundError(code="RIDER_NOT_FOUND", message=f"Rider '{rider_id}' was not found.")
        if actor.role != UserRole.RIDER or path_rider.user_id != actor.id:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="Only the rider who owns this offer can accept it.",
            )

        # Resolve immutable offer metadata (order_id, rider_id) so we can lock in global order.
        meta_stmt = select(RiderOffer.id, RiderOffer.order_id, RiderOffer.rider_id).where(
            RiderOffer.id == offer_id
        )
        meta_row = (await self.session.execute(meta_stmt)).one_or_none()
        if meta_row is None:
            raise NotFoundError(code="OFFER_NOT_FOUND", message=f"Offer '{offer_id}' was not found.")
        _oid_meta, order_id, offer_rider_id = meta_row
        if offer_rider_id != rider_id:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="You cannot accept an offer assigned to another rider.",
            )

        try:
            # GLOBAL LOCK ORDER (prevents deadlocks):
            # 1. Lock Order row first -> serializes two riders racing for the SAME order.
            order_res = await self.session.execute(
                select(Order).where(Order.id == order_id).with_for_update()
            )
            order = order_res.scalar_one_or_none()
            if order is None:
                raise NotFoundError(code="ORDER_NOT_FOUND", message="Order not found.")

            # 2. Lock Rider row second -> serializes ONE rider racing to accept TWO orders.
            rider_res = await self.session.execute(
                select(Rider).where(Rider.id == rider_id).with_for_update()
            )
            rider = rider_res.scalar_one_or_none()
            if rider is None:
                raise NotFoundError(code="RIDER_NOT_FOUND", message="Rider not found.")

            # 3. Lock RiderOffer row third -> serializes duplicate accept/expire on the same offer.
            offer = await self.offer_repo.get_by_id(offer_id, for_update=True)
            if offer is None:
                raise NotFoundError(code="OFFER_NOT_FOUND", message="Offer not found.")

            # Check offer status and expiry inside the locked transaction.
            if offer.status == OfferStatus.EXPIRED:
                raise ConflictError(
                    code="OFFER_EXPIRED",
                    message="This offer has already expired and can no longer be accepted.",
                )
            if offer.status == OfferStatus.ACCEPTED:
                raise ConflictError(
                    code="OFFER_ALREADY_ACCEPTED",
                    message="This offer has already been accepted.",
                )
            if offer.status == OfferStatus.REJECTED:
                raise ConflictError(
                    code="OFFER_REJECTED",
                    message="This offer was rejected and can no longer be accepted.",
                )

            if current >= _ensure_utc(offer.expires_at):
                offer.status = OfferStatus.EXPIRED
                offer.responded_at = current
                await self.session.commit()
                raise ConflictError(
                    code="OFFER_EXPIRED",
                    message="This offer expired before acceptance.",
                )

            # Check order eligibility inside the locked transaction.
            if order.status != OrderStatus.READY:
                raise ConflictError(
                    code="INVALID_STATE_TRANSITION",
                    message=f"Order is in status '{order.status.value}' and cannot be accepted.",
                )
            if order.rider_id is not None:
                raise ConflictError(
                    code="ORDER_ALREADY_ASSIGNED",
                    message="This order has already been assigned to another rider.",
                )

            # Check rider online freshness (60s rule) and capacity inside the locked transaction.
            is_online = await self.location_service.is_rider_online(rider, now=current)
            if not is_online:
                raise ConflictError(
                    code="RIDER_OFFLINE",
                    message="Rider is offline (no location ping within the last 60 seconds).",
                )

            if rider.active_order_count >= rider.capacity:
                raise ConflictError(
                    code="RIDER_AT_CAPACITY",
                    message="Rider has already reached maximum active order capacity.",
                )

            # Atomic conditional updates (defense-in-depth CAS on top of FOR UPDATE locks).
            # 1) Claim order only if still READY and unassigned.
            order_upd = await self.session.execute(
                update(Order)
                .where(
                    Order.id == order.id,
                    Order.status == OrderStatus.READY,
                    Order.rider_id.is_(None),
                )
                .values(rider_id=rider.id, assigned_at=current)
            )
            if order_upd.rowcount != 1:
                await self.session.rollback()
                raise ConflictError(
                    code="ORDER_ALREADY_ASSIGNED",
                    message="This order has already been assigned to another rider.",
                )

            # 2) Atomically increment rider active_order_count only if strictly below capacity.
            rider_upd = await self.session.execute(
                update(Rider)
                .where(
                    Rider.id == rider.id,
                    Rider.active_order_count < Rider.capacity,
                )
                .values(active_order_count=Rider.active_order_count + 1)
            )
            if rider_upd.rowcount != 1:
                await self.session.rollback()
                raise ConflictError(
                    code="RIDER_AT_CAPACITY",
                    message="Rider has already reached maximum active order capacity.",
                )

            # 3) Mark this offer ACCEPTED only if still PENDING.
            offer_upd = await self.session.execute(
                update(RiderOffer)
                .where(
                    RiderOffer.id == offer.id,
                    RiderOffer.status == OfferStatus.PENDING,
                )
                .values(status=OfferStatus.ACCEPTED, responded_at=current)
            )
            if offer_upd.rowcount != 1:
                await self.session.rollback()
                raise ConflictError(
                    code="OFFER_NOT_PENDING",
                    message="This offer is no longer pending and cannot be accepted.",
                )

            await self.offer_repo.expire_other_pending_offers_for_order(
                order_id=order.id,
                exclude_offer_id=offer.id,
                now=current,
            )
            await self.session.commit()
            metrics.inc("tomato_rider_assignments_total", "Total successful rider assignments.")

            # Read committed count for accurate response payload.
            fresh_rider = await self.session.execute(
                select(Rider.active_order_count, Rider.capacity).where(Rider.id == rider.id)
            )
            new_active, capacity_val = fresh_rider.one()

            # Publish post-commit rider assignment + ETA tracking events.
            from app.models.restaurant import Restaurant
            from app.services.eta_service import ETAService
            from app.services.tracking_events import publish_tracking_event

            rest = await self.session.get(Restaurant, order.restaurant_id)
            r_lat, r_lng, _seen, _online = await self.location_service.get_latest_rider_location(rider)
            eta_minutes: int | None = None
            if rest is not None:
                eta = ETAService().calculate_eta(
                    order_status=order.status,
                    restaurant_lat=rest.latitude,
                    restaurant_lng=rest.longitude,
                    delivery_lat=order.delivery_latitude,
                    delivery_lng=order.delivery_longitude,
                    rider_lat=r_lat,
                    rider_lng=r_lng,
                )
                eta_minutes = eta.eta_minutes
                await publish_tracking_event(
                    redis=self.redis,
                    order_id=order.id,
                    event="eta_update",
                    data={"order_id": str(order.id), **eta.to_dict()},
                )
            await publish_tracking_event(
                redis=self.redis,
                order_id=order.id,
                event="status_update",
                data={
                    "order_id": str(order.id),
                    "status": order.status.value,
                    "event_detail": "rider_assigned",
                    "rider_id": str(rider.id),
                    "eta_minutes": eta_minutes,
                },
            )

            return OfferActionResponse(
                offer_id=offer.id,
                order_id=order.id,
                rider_id=rider.id,
                offer_status=OfferStatus.ACCEPTED,
                order_status=OrderStatus.READY,
                active_order_count=int(new_active),
                capacity=int(capacity_val),
                responded_at=current,
            )
        except IntegrityError as exc:
            # Final database-level defense (partial unique index / CHECK constraint).
            await self.session.rollback()
            raise ConflictError(
                code="OFFER_ACCEPT_CONFLICT",
                message="Order assignment failed due to a concurrent update or capacity limit.",
            ) from exc

    async def reject_offer(
        self,
        *,
        rider_id: UUID,
        offer_id: UUID,
        actor: User,
        now: datetime | None = None,
    ) -> OfferActionResponse:
        current = now or utc_now()
        path_rider = await self.rider_repo.get_by_id(rider_id)
        if path_rider is None:
            raise NotFoundError(code="RIDER_NOT_FOUND", message=f"Rider '{rider_id}' was not found.")
        if actor.role != UserRole.RIDER or path_rider.user_id != actor.id:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="Only the rider who owns this offer can reject it.",
            )

        meta_row = (
            await self.session.execute(
                select(RiderOffer.order_id, RiderOffer.rider_id).where(RiderOffer.id == offer_id)
            )
        ).one_or_none()
        if meta_row is None:
            raise NotFoundError(code="OFFER_NOT_FOUND", message=f"Offer '{offer_id}' was not found.")
        order_id, offer_rider_id = meta_row
        if offer_rider_id != rider_id:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="You cannot reject an offer assigned to another rider.",
            )

        order = (
            await self.session.execute(select(Order).where(Order.id == order_id).with_for_update())
        ).scalar_one()
        offer = await self.offer_repo.get_by_id(offer_id, for_update=True)
        assert offer is not None

        if offer.status != OfferStatus.PENDING:
            raise ConflictError(
                code="OFFER_NOT_PENDING",
                message=f"Offer is already in status '{offer.status.value}'.",
            )

        offer.status = OfferStatus.REJECTED
        offer.responded_at = current

        if order.status == OrderStatus.READY and order.rider_id is None:
            order.dispatch_attempts += 1
            await self.enqueue_dispatch_outbox(
                order_id=order.id,
                attempt=order.dispatch_attempts,
                reason="offer_rejected",
            )

        await self.session.commit()
        return OfferActionResponse(
            offer_id=offer.id,
            order_id=order.id,
            rider_id=rider_id,
            offer_status=offer.status,
            order_status=order.status,
            active_order_count=path_rider.active_order_count,
            capacity=path_rider.capacity,
            responded_at=offer.responded_at,
        )

    async def expire_offer(
        self,
        *,
        offer_id: UUID,
        now: datetime | None = None,
    ) -> DispatchOutcome | None:
        """Expire a timed-out PENDING offer and schedule next-rider retry via Outbox."""
        current = now or utc_now()

        meta_row = (
            await self.session.execute(select(RiderOffer.order_id).where(RiderOffer.id == offer_id))
        ).one_or_none()
        if meta_row is None:
            return None
        order_id = meta_row[0]

        order = (
            await self.session.execute(select(Order).where(Order.id == order_id).with_for_update())
        ).scalar_one_or_none()
        offer = await self.offer_repo.get_by_id(offer_id, for_update=True)
        if offer is None or order is None:
            return None

        if offer.status != OfferStatus.PENDING:
            return DispatchOutcome(order_id=order.id, action="skipped", offer_id=offer.id)

        if current < _ensure_utc(offer.expires_at):
            return DispatchOutcome(order_id=order.id, action="skipped", offer_id=offer.id)

        offer.status = OfferStatus.EXPIRED
        offer.responded_at = current
        metrics.inc("tomato_offers_expired_total", "Total rider dispatch offers expired.")

        if order.status == OrderStatus.READY and order.rider_id is None:
            order.dispatch_attempts += 1
            await self.enqueue_dispatch_outbox(
                order_id=order.id,
                attempt=order.dispatch_attempts,
                reason="offer_expired",
            )
            await self.session.commit()
            return DispatchOutcome(
                order_id=order.id,
                action="retry_scheduled",
                offer_id=offer.id,
                next_attempt=order.dispatch_attempts,
            )

        await self.session.commit()
        return DispatchOutcome(order_id=order.id, action="skipped", offer_id=offer.id)

    async def sweep_expired_offers(self, *, now: datetime | None = None) -> int:
        """Safety-net sweeper recovering any offers missed during worker restarts."""
        current = now or utc_now()
        expired_ids = await self.offer_repo.list_expired_pending_offer_ids(now=current)
        count = 0
        for offer_id in expired_ids:
            outcome = await self.expire_offer(offer_id=offer_id, now=current)
            if outcome is not None and outcome.action != "skipped":
                count += 1
        return count
