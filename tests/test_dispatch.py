from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.errors import ConflictError
from app.models.enums import OfferStatus, OrderStatus, OutboxStatus, UserRole
from app.models.mixins import utc_now
from app.models.order import Order
from app.models.outbox_event import OutboxEvent
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.services.dispatch_service import DispatchService
from app.services.location_service import RIDERS_GEO_KEY, RIDERS_LAST_SEEN_KEY
from tests.conftest import auth_headers, mark_order_paid_and_placed
from tests.fake_redis import FakeRedis


async def _create_ready_order(
    client: AsyncClient,
    db_session: AsyncSession,
    actors: dict[str, Any],
    key: str,
) -> UUID:
    res = await client.post(
        "/api/orders",
        json={
            "restaurant_id": str(actors["restaurant"].id),
            "items": [{"menu_item_id": "butter-chicken", "quantity": 1}],
            "delivery_address": "Indiranagar, Bengaluru",
            "delivery_latitude": 12.9716,
            "delivery_longitude": 77.5946,
        },
        headers={
            **auth_headers(actors["customer_user"].id, UserRole.CUSTOMER),
            "Idempotency-Key": key,
        },
    )
    assert res.status_code == 201
    order_id = UUID(res.json()["id"])
    await mark_order_paid_and_placed(db_session, order_id, status=OrderStatus.ACCEPTED)

    ready_res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "READY"},
        headers=auth_headers(actors["owner_user"].id, UserRole.RESTAURANT),
    )
    assert ready_res.status_code == 200
    assert ready_res.json()["status"] == "READY"
    return order_id


async def _ping_rider(redis: FakeRedis, rider_id: UUID, lat: float, lng: float, age_sec: float = 0) -> None:
    ts = utc_now().timestamp() - age_sec
    await redis.geoadd(RIDERS_GEO_KEY, (lng, lat, str(rider_id)))
    await redis.zadd(RIDERS_LAST_SEEN_KEY, {str(rider_id): ts})


@pytest.mark.asyncio
async def test_ready_order_creates_outbox_event_not_sync_offer(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_ready_order(client, db_session, seeded_actors, "disp-outbox-1")

    events = list(
        (
            await db_session.execute(
                select(OutboxEvent).where(OutboxEvent.aggregate_id == order_id)
            )
        )
        .scalars()
        .all()
    )
    assert len(events) == 1
    assert events[0].event_type == "order.ready_for_dispatch"
    assert events[0].status == OutboxStatus.PENDING

    # No synchronous offer was created inside the HTTP request!
    offers = list(
        (await db_session.execute(select(RiderOffer).where(RiderOffer.order_id == order_id)))
        .scalars()
        .all()
    )
    assert offers == []


@pytest.mark.asyncio
async def test_nearest_online_rider_gets_offer_and_exact_contract(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_ready_order(client, db_session, seeded_actors, "disp-nearest-1")
    rest = seeded_actors["restaurant"]
    rider_near = seeded_actors["rider"]
    rider_far = seeded_actors["other_rider"]

    # Place rider_near ~0.3km away, rider_far ~4km away
    await _ping_rider(fake_redis, rider_near.id, rest.latitude + 0.002, rest.longitude + 0.002)
    await _ping_rider(fake_redis, rider_far.id, rest.latitude + 0.03, rest.longitude + 0.03)

    outcome = await DispatchService(db_session, redis=fake_redis).dispatch_order(order_id=order_id)
    assert outcome.action == "offer_created"
    assert outcome.rider_id == rider_near.id

    # Verify exact GET /api/riders/{id}/offers contract
    res = await client.get(
        f"/api/riders/{rider_near.id}/offers",
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert res.status_code == 200
    body = res.json()
    assert list(body.keys()) == ["offers"]
    assert len(body["offers"]) == 1
    assert set(body["offers"][0].keys()) == {"offer_id", "order_id"}
    assert body["offers"][0]["order_id"] == str(order_id)


@pytest.mark.asyncio
async def test_offline_and_full_capacity_riders_excluded(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_ready_order(client, db_session, seeded_actors, "disp-filter-1")
    rest = seeded_actors["restaurant"]
    rider_1: Rider = seeded_actors["rider"]
    rider_2: Rider = seeded_actors["other_rider"]

    # Rider 1 is closest BUT silent for 90s (offline)
    await _ping_rider(fake_redis, rider_1.id, rest.latitude + 0.001, rest.longitude, age_sec=90)
    # Rider 2 is close and online BUT already at full capacity
    rider_2.active_order_count = rider_2.capacity
    await db_session.commit()
    await _ping_rider(fake_redis, rider_2.id, rest.latitude + 0.005, rest.longitude, age_sec=0)

    outcome = await DispatchService(db_session, redis=fake_redis).dispatch_order(order_id=order_id)
    assert outcome.action == "retry_scheduled"
    assert outcome.retry_after_seconds is not None and outcome.retry_after_seconds > 0


@pytest.mark.asyncio
async def test_offer_expiry_retries_next_rider_and_blocks_late_accept(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_ready_order(client, db_session, seeded_actors, "disp-expiry-1")
    rest = seeded_actors["restaurant"]
    rider_1 = seeded_actors["rider"]
    rider_2 = seeded_actors["other_rider"]

    await _ping_rider(fake_redis, rider_1.id, rest.latitude + 0.002, rest.longitude)
    await _ping_rider(fake_redis, rider_2.id, rest.latitude + 0.015, rest.longitude)

    service = DispatchService(db_session, redis=fake_redis)
    first_outcome = await service.dispatch_order(order_id=order_id)
    assert first_outcome.rider_id == rider_1.id
    offer_1_id = first_outcome.offer_id
    assert offer_1_id is not None

    # Advance time past 30s TTL -> late acceptance MUST return 409 OFFER_EXPIRED
    offer_1 = await db_session.get(RiderOffer, offer_1_id)
    assert offer_1 is not None
    offer_1.expires_at = utc_now() - timedelta(seconds=5)
    await db_session.commit()

    late_res = await client.post(
        f"/api/riders/{rider_1.id}/offers/{offer_1_id}/accept",
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert late_res.status_code == 409
    assert late_res.json()["error"]["code"] == "OFFER_EXPIRED"

    # Trigger expiry sweep / retry -> rider_2 gets the next offer
    await service.expire_offer(offer_id=offer_1_id)
    second_outcome = await service.dispatch_order(order_id=order_id)
    assert second_outcome.action == "offer_created"
    assert second_outcome.rider_id == rider_2.id


@pytest.mark.asyncio
async def test_wrong_rider_cannot_accept_another_riders_offer(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_ready_order(client, db_session, seeded_actors, "disp-wrong-rider-1")
    rest = seeded_actors["restaurant"]
    rider_1 = seeded_actors["rider"]
    rider_2 = seeded_actors["other_rider"]

    await _ping_rider(fake_redis, rider_1.id, rest.latitude + 0.002, rest.longitude)
    outcome = await DispatchService(db_session, redis=fake_redis).dispatch_order(order_id=order_id)
    assert outcome.offer_id is not None

    res = await client.post(
        f"/api/riders/{rider_2.id}/offers/{outcome.offer_id}/accept",
        headers=auth_headers(seeded_actors["other_rider_user"].id, UserRole.RIDER),
    )
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_reject_offer_schedules_next_rider_outbox_retry(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_ready_order(client, db_session, seeded_actors, "disp-reject-1")
    rest = seeded_actors["restaurant"]
    rider_1 = seeded_actors["rider"]
    rider_2 = seeded_actors["other_rider"]

    await _ping_rider(fake_redis, rider_1.id, rest.latitude + 0.002, rest.longitude)
    await _ping_rider(fake_redis, rider_2.id, rest.latitude + 0.01, rest.longitude)

    service = DispatchService(db_session, redis=fake_redis)
    first = await service.dispatch_order(order_id=order_id)
    assert first.offer_id is not None

    reject_res = await client.post(
        f"/api/riders/{rider_1.id}/offers/{first.offer_id}/reject",
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert reject_res.status_code == 200
    assert reject_res.json()["offer_status"] == "REJECTED"

    second = await service.dispatch_order(order_id=order_id)
    assert second.action == "offer_created"
    assert second.rider_id == rider_2.id


@pytest.mark.asyncio
async def test_concurrent_accept_same_order_only_one_wins(
    tmp_path: Any,
    fake_redis: FakeRedis,
) -> None:
    """Two separate DB connections race to accept the same order simultaneously.

    NOTE: Uses file-backed SQLite (WAL) locally; PostgreSQL SELECT FOR UPDATE verification
    is still required in Docker/CI.
    """
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.core.security import hash_password
    from app.db.base import Base
    from app.models.customer import Customer
    from app.models.enums import PaymentStatus
    from app.models.restaurant import Restaurant
    from app.models.user import User

    db_file = tmp_path / "conc_same_order.db"
    eng = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(eng.sync_engine, "connect")
    def _cfg(conn: Any, _rec: Any) -> None:
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=10000")
        cur.close()

    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
    async with factory() as seed:
        c_user = User(email="c@t.com", full_name="Cust", password_hash=hash_password("Pass1234!"), role=UserRole.CUSTOMER)
        o_user = User(email="o@t.com", full_name="Own", password_hash=hash_password("Pass1234!"), role=UserRole.RESTAURANT)
        r_user = User(email="r@t.com", full_name="Rid", password_hash=hash_password("Pass1234!"), role=UserRole.RIDER)
        seed.add_all([c_user, o_user, r_user])
        await seed.flush()
        cust = Customer(user_id=c_user.id)
        rest = Restaurant(owner_id=o_user.id, name="R", slug="r-1", address="Addr", latitude=12.93, longitude=77.62, menu=[])
        rider = Rider(user_id=r_user.id, capacity=2, active_order_count=0, is_online=True, last_seen=utc_now())
        seed.add_all([cust, rest, rider])
        await seed.flush()
        order = Order(
            customer_id=cust.id,
            restaurant_id=rest.id,
            status=OrderStatus.READY,
            payment_status=PaymentStatus.CAPTURED,
            total=100,
            delivery_address="Indiranagar",
            delivery_latitude=12.97,
            delivery_longitude=77.59,
        )
        seed.add(order)
        await seed.flush()
        offer = RiderOffer(order_id=order.id, rider_id=rider.id, status=OfferStatus.PENDING, expires_at=utc_now() + timedelta(seconds=30))
        seed.add(offer)
        await seed.commit()
        order_id, rider_id, offer_id = order.id, rider.id, offer.id
        rider_actor = r_user

    await _ping_rider(fake_redis, rider_id, 12.93, 77.62)

    # Also prove the partial unique index blocks a second ACCEPTED offer for the same order.
    async def _attempt_accept() -> str:
        async with factory() as sess:
            try:
                await DispatchService(sess, redis=fake_redis).accept_offer(
                    rider_id=rider_id, offer_id=offer_id, actor=rider_actor
                )
                return "accepted"
            except ConflictError:
                return "conflict"

    results = await asyncio.gather(_attempt_accept(), _attempt_accept())
    assert results.count("accepted") == 1
    assert results.count("conflict") == 1

    async with factory() as check:
        saved_order = await check.get(Order, order_id)
        saved_rider = await check.get(Rider, rider_id)
        assert saved_order is not None and saved_rider is not None
        assert saved_order.rider_id == rider_id
        assert saved_rider.active_order_count == 1

        # Verify DB partial unique index rejects a second ACCEPTED offer for the same order
        from sqlalchemy.exc import IntegrityError

        dup_accepted = RiderOffer(
            order_id=order_id,
            rider_id=rider_id,
            status=OfferStatus.ACCEPTED,
            expires_at=utc_now() + timedelta(seconds=30),
        )
        check.add(dup_accepted)
        with pytest.raises(IntegrityError):
            await check.flush()
        await check.rollback()

    await eng.dispose()


@pytest.mark.asyncio
async def test_concurrent_accept_two_orders_never_exceeds_rider_capacity(
    tmp_path: Any,
    fake_redis: FakeRedis,
) -> None:
    """One rider with capacity=1 accepts two different READY orders concurrently across 2 connections."""
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.core.security import hash_password
    from app.db.base import Base
    from app.models.customer import Customer
    from app.models.enums import PaymentStatus
    from app.models.restaurant import Restaurant
    from app.models.user import User

    db_file = tmp_path / "conc_capacity.db"
    eng = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(eng.sync_engine, "connect")
    def _cfg(conn: Any, _rec: Any) -> None:
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=10000")
        cur.close()

    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
    async with factory() as seed:
        c_user = User(email="c2@t.com", full_name="Cust", password_hash=hash_password("Pass1234!"), role=UserRole.CUSTOMER)
        o_user = User(email="o2@t.com", full_name="Own", password_hash=hash_password("Pass1234!"), role=UserRole.RESTAURANT)
        r_user = User(email="r2@t.com", full_name="Rid", password_hash=hash_password("Pass1234!"), role=UserRole.RIDER)
        seed.add_all([c_user, o_user, r_user])
        await seed.flush()
        cust = Customer(user_id=c_user.id)
        rest = Restaurant(owner_id=o_user.id, name="R2", slug="r-2", address="Addr", latitude=12.93, longitude=77.62, menu=[])
        rider = Rider(user_id=r_user.id, capacity=1, active_order_count=0, is_online=True, last_seen=utc_now())
        seed.add_all([cust, rest, rider])
        await seed.flush()
        order_a = Order(
            customer_id=cust.id, restaurant_id=rest.id, status=OrderStatus.READY,
            payment_status=PaymentStatus.CAPTURED, total=100,
            delivery_address="Indiranagar", delivery_latitude=12.97, delivery_longitude=77.59,
        )
        order_b = Order(
            customer_id=cust.id, restaurant_id=rest.id, status=OrderStatus.READY,
            payment_status=PaymentStatus.CAPTURED, total=100,
            delivery_address="Indiranagar", delivery_latitude=12.97, delivery_longitude=77.59,
        )
        seed.add_all([order_a, order_b])
        await seed.flush()
        expires = utc_now() + timedelta(seconds=30)
        offer_a = RiderOffer(order_id=order_a.id, rider_id=rider.id, status=OfferStatus.PENDING, expires_at=expires)
        offer_b = RiderOffer(order_id=order_b.id, rider_id=rider.id, status=OfferStatus.PENDING, expires_at=expires)
        seed.add_all([offer_a, offer_b])
        await seed.commit()
        rider_id, offer_a_id, offer_b_id = rider.id, offer_a.id, offer_b.id
        rider_actor = r_user

    await _ping_rider(fake_redis, rider_id, 12.93, 77.62)

    async def _attempt(oid: UUID) -> str:
        async with factory() as sess:
            try:
                await DispatchService(sess, redis=fake_redis).accept_offer(
                    rider_id=rider_id, offer_id=oid, actor=rider_actor
                )
                return "accepted"
            except ConflictError:
                return "conflict"

    results = await asyncio.gather(_attempt(offer_a_id), _attempt(offer_b_id))
    assert results.count("accepted") == 1
    assert results.count("conflict") == 1

    async with factory() as check:
        r1 = await check.get(Rider, rider_id)
        assert r1 is not None
        assert r1.active_order_count == 1
        assert r1.active_order_count <= r1.capacity

    await eng.dispose()


@pytest.mark.asyncio
async def test_delivered_order_frees_rider_capacity(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    rider_1: Rider = seeded_actors["rider"]
    rider_1.active_order_count = 0
    await db_session.commit()
    await _ping_rider(fake_redis, rider_1.id, 12.9352, 77.6245)

    order_id = await _create_ready_order(client, db_session, seeded_actors, "disp-free-cap-1")
    out = await DispatchService(db_session, redis=fake_redis).dispatch_order(order_id=order_id)
    assert out.offer_id is not None

    accept = await client.post(
        f"/api/riders/{rider_1.id}/offers/{out.offer_id}/accept",
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert accept.status_code == 200
    assert accept.json()["active_order_count"] == 1

    pickup = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "PICKED_UP"},
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert pickup.status_code == 200

    deliver = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "DELIVERED"},
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert deliver.status_code == 200

    await db_session.refresh(rider_1)
    assert rider_1.active_order_count == 0
