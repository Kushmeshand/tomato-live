from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OrderStatus, UserRole
from app.models.mixins import utc_now
from app.models.rider import Rider
from app.services.location_service import (
    RIDERS_GEO_KEY,
    RIDERS_LAST_SEEN_KEY,
    LocationService,
)
from tests.conftest import auth_headers, mark_order_paid_and_placed
from tests.fake_redis import FakeRedis


@pytest.mark.asyncio
async def test_valid_location_ping_stores_in_redis_geo_and_throttles_db(
    client: AsyncClient,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    rider = seeded_actors["rider"]
    headers = auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER)

    # First ping syncs to DB (because last_seen is old/seeded or first Redis ping)
    first = await client.post(
        f"/api/riders/{rider.id}/location",
        json={"lat": 12.9355, "lng": 77.6248},
        headers=headers,
    )
    assert first.status_code == 200
    assert first.json()["is_online"] is True

    pos = await fake_redis.geopos(RIDERS_GEO_KEY, str(rider.id))
    assert pos[0] is not None
    lng_val, lat_val = pos[0]
    assert abs(lat_val - 12.9355) < 1e-6
    assert abs(lng_val - 77.6248) < 1e-6

    score = await fake_redis.zscore(RIDERS_LAST_SEEN_KEY, str(rider.id))
    assert score is not None

    # Immediate second ping 5s later updates Redis GEO without hitting PostgreSQL!
    second = await client.post(
        f"/api/riders/{rider.id}/location",
        json={"lat": 12.9360, "lng": 77.6252},
        headers=headers,
    )
    assert second.status_code == 200
    assert second.json()["synced_to_db"] is False

    # Redis has the brand-new coordinates
    pos2 = await fake_redis.geopos(RIDERS_GEO_KEY, str(rider.id))
    assert pos2[0] is not None
    assert abs(pos2[0][1] - 12.9360) < 1e-6


@pytest.mark.asyncio
async def test_invalid_coordinates_and_wrong_rider_rejected(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    rider = seeded_actors["rider"]
    headers = auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER)

    bad_lat = await client.post(
        f"/api/riders/{rider.id}/location",
        json={"lat": 95.0, "lng": 77.6},
        headers=headers,
    )
    assert bad_lat.status_code == 422

    bad_lng = await client.post(
        f"/api/riders/{rider.id}/location",
        json={"lat": 12.9, "lng": 200.0},
        headers=headers,
    )
    assert bad_lng.status_code == 422

    # Another rider cannot spoof this rider's location
    other_headers = auth_headers(seeded_actors["other_rider_user"].id, UserRole.RIDER)
    forbidden = await client.post(
        f"/api/riders/{rider.id}/location",
        json={"lat": 12.93, "lng": 77.62},
        headers=other_headers,
    )
    assert forbidden.status_code == 403


@pytest.mark.asyncio
async def test_rider_marked_offline_after_60_seconds_silence(
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    rider: Rider = seeded_actors["rider"]
    service = LocationService(db_session, redis=fake_redis)

    now = utc_now()
    stale_ts = (now - timedelta(seconds=75)).timestamp()
    await fake_redis.geoadd(RIDERS_GEO_KEY, (77.6245, 12.9352, str(rider.id)))
    await fake_redis.zadd(RIDERS_LAST_SEEN_KEY, {str(rider.id): stale_ts})

    assert await service.is_rider_online(rider, now=now) is False

    cleaned = await service.cleanup_stale_riders(now=now)
    assert cleaned >= 1

    assert await fake_redis.zscore(RIDERS_LAST_SEEN_KEY, str(rider.id)) is None
    await db_session.refresh(rider)
    assert rider.is_online is False


@pytest.mark.asyncio
async def test_order_tracking_exposes_latest_redis_location(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    rider = seeded_actors["rider"]
    order_res = await client.post(
        "/api/orders",
        json={
            "restaurant_id": str(seeded_actors["restaurant"].id),
            "items": [{"menu_item_id": "butter-chicken", "quantity": 1}],
            "delivery_address": "Indiranagar, Bengaluru",
            "delivery_latitude": 12.9716,
            "delivery_longitude": 77.5946,
        },
        headers={
            **auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
            "Idempotency-Key": "track-redis-1",
        },
    )
    order_id = order_res.json()["id"]
    await mark_order_paid_and_placed(
        db_session,
        UUID(order_id),
        rider_id=rider.id,
        status=OrderStatus.PICKED_UP,
    )

    await client.post(
        f"/api/riders/{rider.id}/location",
        json={"lat": 12.9501, "lng": 77.6112},
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )

    track = await client.get(
        f"/api/orders/{order_id}",
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert track.status_code == 200
    rider_info = track.json()["rider"]
    assert rider_info is not None
    assert abs(rider_info["current_latitude"] - 12.9501) < 1e-6
    assert abs(rider_info["current_longitude"] - 77.6112) < 1e-6
    assert rider_info["is_online"] is True
