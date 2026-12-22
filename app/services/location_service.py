from __future__ import annotations

import logging
import math
from datetime import UTC, datetime
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import ForbiddenError, NotFoundError
from app.models.enums import UserRole
from app.models.mixins import utc_now
from app.models.rider import Rider
from app.models.user import User
from app.repositories.rider_repository import RiderRepository
from app.schemas.rider import RiderLocationResponse

logger = logging.getLogger("tomato_live.location")

# Two compact Redis keys hold ALL riders' live positions & heartbeats (zero per-ping key spam).
RIDERS_GEO_KEY = "riders:locations"
RIDERS_LAST_SEEN_KEY = "riders:last_seen"


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometers between two (lat, lng) points."""
    r = 6371.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


class LocationService:
    def __init__(self, session: AsyncSession, redis: Redis | None = None) -> None:
        self.session = session
        self.redis = redis
        self.rider_repo = RiderRepository(session)

    async def update_rider_location(
        self,
        *,
        rider_id: UUID,
        lat: float,
        lng: float,
        actor: User,
    ) -> RiderLocationResponse:
        rider = await self.rider_repo.get_by_id(rider_id)
        if rider is None:
            raise NotFoundError(code="RIDER_NOT_FOUND", message=f"Rider '{rider_id}' was not found.")

        if actor.role != UserRole.ADMIN and (
            actor.role != UserRole.RIDER or rider.user_id != actor.id
        ):
            raise ForbiddenError(
                code="FORBIDDEN",
                message="You can only update location for your own rider profile.",
            )

        now = utc_now()
        now_ts = now.timestamp()
        member = str(rider.id)

        # 1. Write latest coordinates (longitude FIRST in Redis GEO!) and heartbeat to Redis.
        redis_written = False
        if self.redis is not None:
            try:
                pipe = self.redis.pipeline(transaction=False)
                pipe.geoadd(RIDERS_GEO_KEY, (lng, lat, member))
                pipe.zadd(RIDERS_LAST_SEEN_KEY, {member: now_ts})
                await pipe.execute()
                redis_written = True
            except Exception as exc:  # pragma: no cover - network dependent
                logger.warning("Redis location write failed for rider %s: %s", rider.id, exc)

        # 2. Throttle PostgreSQL writes on high-frequency 5-second GPS pings.
        # Sync immediately if Redis write failed, rider was offline, first ping, or sync interval elapsed.
        last_seen_utc = _ensure_utc(rider.last_seen)
        needs_db_sync = (
            not redis_written
            or not rider.is_online
            or last_seen_utc is None
            or (now - last_seen_utc).total_seconds() >= settings.RIDER_DB_SYNC_INTERVAL_SECONDS
        )
        if needs_db_sync:
            rider.is_online = True
            rider.last_seen = now
            rider.current_latitude = lat
            rider.current_longitude = lng
            await self.session.commit()

        # 3. Publish real-time location_update + eta_update for all active assigned orders.
        if self.redis is not None:
            await self._publish_active_order_updates(rider=rider, lat=lat, lng=lng)

        return RiderLocationResponse(
            rider_id=rider.id,
            lat=lat,
            lng=lng,
            is_online=True,
            last_seen=now,
            synced_to_db=needs_db_sync,
        )

    async def _publish_active_order_updates(self, *, rider: Rider, lat: float, lng: float) -> None:
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        from app.models.enums import OrderStatus
        from app.models.order import Order
        from app.services.eta_service import ETAService
        from app.services.tracking_events import publish_tracking_event

        stmt = (
            select(Order)
            .options(selectinload(Order.restaurant))
            .where(
                Order.rider_id == rider.id,
                Order.status.in_([OrderStatus.ACCEPTED, OrderStatus.READY, OrderStatus.PICKED_UP]),
            )
        )
        active_orders = list((await self.session.execute(stmt)).scalars().all())
        eta_service = ETAService()
        for order in active_orders:
            eta = eta_service.calculate_eta(
                order_status=order.status,
                restaurant_lat=order.restaurant.latitude,
                restaurant_lng=order.restaurant.longitude,
                delivery_lat=order.delivery_latitude,
                delivery_lng=order.delivery_longitude,
                rider_lat=lat,
                rider_lng=lng,
            )
            await publish_tracking_event(
                redis=self.redis,
                order_id=order.id,
                event="location_update",
                data={
                    "order_id": str(order.id),
                    "rider_id": str(rider.id),
                    "lat": lat,
                    "lng": lng,
                    "eta_minutes": eta.eta_minutes,
                },
            )
            await publish_tracking_event(
                redis=self.redis,
                order_id=order.id,
                event="eta_update",
                data={"order_id": str(order.id), **eta.to_dict()},
            )

    async def get_latest_rider_location(
        self, rider: Rider
    ) -> tuple[float | None, float | None, datetime | None, bool]:
        """Return (lat, lng, last_seen, is_online) preferring fresh Redis state."""
        now = utc_now()
        now_ts = now.timestamp()
        member = str(rider.id)

        if self.redis is not None:
            try:
                score = await self.redis.zscore(RIDERS_LAST_SEEN_KEY, member)
                pos_list = await self.redis.geopos(RIDERS_GEO_KEY, member)
                if score is not None:
                    last_seen = datetime.fromtimestamp(float(score), tz=UTC)
                    is_online = (now_ts - float(score)) <= settings.RIDER_OFFLINE_AFTER_SECONDS
                    if pos_list and pos_list[0] is not None:
                        lng_val, lat_val = pos_list[0]
                        return float(lat_val), float(lng_val), last_seen, is_online
                    return rider.current_latitude, rider.current_longitude, last_seen, is_online
            except Exception as exc:  # pragma: no cover - network dependent
                logger.warning("Redis location read failed for rider %s: %s", rider.id, exc)

        # Fallback to PostgreSQL snapshot when Redis is unavailable/disabled
        last_seen_utc = _ensure_utc(rider.last_seen)
        is_online = bool(
            rider.is_online
            and last_seen_utc is not None
            and (now - last_seen_utc).total_seconds() <= settings.RIDER_OFFLINE_AFTER_SECONDS
        )
        return rider.current_latitude, rider.current_longitude, last_seen_utc, is_online

    async def is_rider_online(self, rider: Rider, *, now: datetime | None = None) -> bool:
        """Check whether rider has pinged within RIDER_OFFLINE_AFTER_SECONDS (60s)."""
        current = now or utc_now()
        now_ts = current.timestamp()
        member = str(rider.id)

        if self.redis is not None:
            try:
                score = await self.redis.zscore(RIDERS_LAST_SEEN_KEY, member)
                if score is not None:
                    return (now_ts - float(score)) <= settings.RIDER_OFFLINE_AFTER_SECONDS
            except Exception as exc:  # pragma: no cover - network dependent
                logger.warning("Redis online check failed for rider %s: %s", rider.id, exc)

        last_seen_utc = _ensure_utc(rider.last_seen)
        return bool(
            rider.is_online
            and last_seen_utc is not None
            and (current - last_seen_utc).total_seconds() <= settings.RIDER_OFFLINE_AFTER_SECONDS
        )

    async def find_nearby_online_riders(
        self,
        *,
        latitude: float,
        longitude: float,
        radius_km: float | None = None,
        now: datetime | None = None,
    ) -> list[tuple[UUID, float]]:
        """Return list of (rider_id, distance_km) sorted nearest-first, excluding stale riders."""
        current = now or utc_now()
        now_ts = current.timestamp()
        cutoff_ts = now_ts - settings.RIDER_OFFLINE_AFTER_SECONDS
        effective_radius = radius_km if radius_km is not None else settings.DISPATCH_SEARCH_RADIUS_KM

        if self.redis is not None:
            try:
                raw_results = await self.redis.geosearch(
                    RIDERS_GEO_KEY,
                    longitude=longitude,
                    latitude=latitude,
                    radius=effective_radius,
                    unit="km",
                    sort="ASC",
                    withdist=True,
                )
                candidates: list[tuple[UUID, float]] = []
                for entry in raw_results:
                    raw_id, dist = entry[0], float(entry[1])
                    member = raw_id.decode("utf-8") if isinstance(raw_id, bytes) else str(raw_id)
                    score = await self.redis.zscore(RIDERS_LAST_SEEN_KEY, member)
                    if score is None or float(score) < cutoff_ts:
                        continue
                    try:
                        candidates.append((UUID(member), round(dist, 4)))
                    except ValueError:
                        continue
                return candidates
            except Exception as exc:  # pragma: no cover - network dependent
                logger.warning("Redis GEOSEARCH failed; falling back to DB query: %s", exc)

        # Fallback: compute Haversine distance against online DB riders (used in Redis-less tests)
        from sqlalchemy import select

        stmt = select(Rider).where(
            Rider.is_online.is_(True),
            Rider.current_latitude.is_not(None),
            Rider.current_longitude.is_not(None),
        )
        res = await self.session.execute(stmt)
        riders = list(res.scalars().all())

        scored: list[tuple[UUID, float]] = []
        for rider in riders:
            last_seen_utc = _ensure_utc(rider.last_seen)
            if last_seen_utc is None or last_seen_utc.timestamp() < cutoff_ts:
                continue
            dist = haversine_km(
                latitude,
                longitude,
                float(rider.current_latitude),  # type: ignore[arg-type]
                float(rider.current_longitude),  # type: ignore[arg-type]
            )
            if dist <= effective_radius:
                scored.append((rider.id, round(dist, 4)))

        scored.sort(key=lambda item: (item[1], str(item[0])))
        return scored

    async def cleanup_stale_riders(self, *, now: datetime | None = None) -> int:
        """Mark riders silent longer than RIDER_OFFLINE_AFTER_SECONDS as offline."""
        current = now or utc_now()
        cutoff_dt = current.timestamp() - settings.RIDER_OFFLINE_AFTER_SECONDS
        stale_ids: list[UUID] = []

        if self.redis is not None:
            try:
                raw_stale = await self.redis.zrangebyscore(RIDERS_LAST_SEEN_KEY, "-inf", cutoff_dt)
                members = [
                    m.decode("utf-8") if isinstance(m, bytes) else str(m) for m in raw_stale
                ]
                if members:
                    pipe = self.redis.pipeline(transaction=False)
                    pipe.zrem(RIDERS_LAST_SEEN_KEY, *members)
                    pipe.zrem(RIDERS_GEO_KEY, *members)
                    await pipe.execute()
                    for member in members:
                        try:
                            stale_ids.append(UUID(member))
                        except ValueError:
                            continue
            except Exception as exc:  # pragma: no cover - network dependent
                logger.warning("Redis stale rider cleanup failed: %s", exc)

        from datetime import timedelta

        cutoff_datetime = current - timedelta(seconds=settings.RIDER_OFFLINE_AFTER_SECONDS)
        if stale_ids:
            await self.session.execute(
                update(Rider)
                .where(Rider.id.in_(stale_ids), Rider.is_online.is_(True))
                .values(is_online=False)
            )
        # Also sweep any DB rows still marked online whose DB heartbeat expired
        res = await self.session.execute(
            update(Rider)
            .where(
                Rider.is_online.is_(True),
                (Rider.last_seen.is_(None)) | (Rider.last_seen < cutoff_datetime),
            )
            .values(is_online=False)
        )
        await self.session.commit()
        return max(len(stale_ids), int(res.rowcount or 0))
