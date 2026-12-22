"""Live PostgreSQL + Redis integration & concurrency tests.

These tests are SKIPPED unless LIVE_INFRA_TESTS=1 is set and real PostgreSQL + Redis
are reachable (e.g. after running `docker compose up -d postgres redis`).

Run with:
    LIVE_INFRA_TESTS=1 POSTGRES_TEST_URL=postgresql+asyncpg://tomato:tomato@localhost:5432/tomato_live REDIS_TEST_URL=redis://localhost:6379/0 pytest tests/test_live_postgres_redis.py
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.security import hash_password
from app.models.customer import Customer
from app.models.enums import OfferStatus, OrderStatus, OutboxStatus, PaymentStatus, UserRole
from app.models.mixins import utc_now
from app.models.order import Order
from app.models.outbox_event import OutboxEvent
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.models.user import User
from app.repositories.outbox_repository import OutboxRepository
from app.services.dispatch_service import DispatchService
from app.services.location_service import RIDERS_GEO_KEY, RIDERS_LAST_SEEN_KEY
from app.services.tracking_events import publish_tracking_event, tracking_channel

LIVE_ENABLED = os.getenv("LIVE_INFRA_TESTS") == "1"
PG_URL = os.getenv("POSTGRES_TEST_URL", "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato_live")
REDIS_URL = os.getenv("REDIS_TEST_URL", "redis://localhost:6379/0")

pytestmark = pytest.mark.skipif(
    not LIVE_ENABLED,
    reason="Set LIVE_INFRA_TESTS=1 with running PostgreSQL & Redis (Docker Compose) to execute.",
)


@pytest.mark.asyncio
async def test_live_redis_geo_and_pubsub() -> None:
    redis = Redis.from_url(REDIS_URL, decode_responses=True)
    try:
        rider_id = str(uuid4())
        order_id = str(uuid4())
        now_ts = utc_now().timestamp()
        await redis.geoadd(RIDERS_GEO_KEY, (77.6245, 12.9352, rider_id))
        await redis.zadd(RIDERS_LAST_SEEN_KEY, {rider_id: now_ts})

        found = await redis.geosearch(
            RIDERS_GEO_KEY,
            longitude=77.6245,
            latitude=12.9352,
            radius=5,
            unit="km",
            sort="ASC",
            withdist=True,
        )
        assert any(m == rider_id for m, _d in found)

        pubsub = redis.pubsub()
        await pubsub.subscribe(tracking_channel(order_id))
        await publish_tracking_event(
            redis=redis,
            order_id=order_id,
            event="location_update",
            data={"order_id": order_id, "rider_id": rider_id, "lat": 12.9352, "lng": 77.6245},
        )
        msg = None
        for _ in range(5):
            candidate = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if candidate is not None and candidate.get("type") == "message":
                msg = candidate
                break
        assert msg is not None
        assert json.loads(msg["data"])["event"] == "location_update"
        await pubsub.aclose()

        await redis.zrem(RIDERS_GEO_KEY, rider_id)
        await redis.zrem(RIDERS_LAST_SEEN_KEY, rider_id)
    finally:
        await redis.aclose()


@pytest.mark.asyncio
async def test_live_postgres_for_update_skip_locked_and_capacity_concurrency() -> None:
    eng = create_async_engine(PG_URL, pool_size=10)
    factory = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
    redis = Redis.from_url(REDIS_URL, decode_responses=True)

    try:
        async with factory() as seed:
            c_user = User(email=f"lc-{uuid4().hex[:6]}@t.com", full_name="C", password_hash=hash_password("Pass1234!"), role=UserRole.CUSTOMER)
            o_user = User(email=f"lo-{uuid4().hex[:6]}@t.com", full_name="O", password_hash=hash_password("Pass1234!"), role=UserRole.RESTAURANT)
            r_user = User(email=f"lr-{uuid4().hex[:6]}@t.com", full_name="R", password_hash=hash_password("Pass1234!"), role=UserRole.RIDER)
            seed.add_all([c_user, o_user, r_user])
            await seed.flush()
            cust = Customer(user_id=c_user.id)
            rest = Restaurant(owner_id=o_user.id, name="Live", slug=f"live-{uuid4().hex[:6]}", address="Addr", latitude=12.93, longitude=77.62, menu=[])
            rider = Rider(user_id=r_user.id, capacity=1, active_order_count=0, is_online=True, last_seen=utc_now())
            seed.add_all([cust, rest, rider])
            await seed.flush()
            order_a = Order(customer_id=cust.id, restaurant_id=rest.id, status=OrderStatus.READY, payment_status=PaymentStatus.CAPTURED, total=100, delivery_address="A", delivery_latitude=12.97, delivery_longitude=77.59)
            order_b = Order(customer_id=cust.id, restaurant_id=rest.id, status=OrderStatus.READY, payment_status=PaymentStatus.CAPTURED, total=100, delivery_address="B", delivery_latitude=12.97, delivery_longitude=77.59)
            seed.add_all([order_a, order_b])
            await seed.flush()
            exp = utc_now() + timedelta(seconds=30)
            offer_a = RiderOffer(order_id=order_a.id, rider_id=rider.id, status=OfferStatus.PENDING, expires_at=exp)
            offer_b = RiderOffer(order_id=order_b.id, rider_id=rider.id, status=OfferStatus.PENDING, expires_at=exp)
            outbox = OutboxEvent(aggregate_type="order", aggregate_id=order_a.id, event_type="order.ready_for_dispatch", payload={"order_id": str(order_a.id)}, status=OutboxStatus.PENDING)
            seed.add_all([offer_a, offer_b, outbox])
            await seed.commit()
            rid, r_actor, oa_id, ob_id, outbox_id = rider.id, r_user, offer_a.id, offer_b.id, outbox.id

        await redis.geoadd(RIDERS_GEO_KEY, (77.62, 12.93, str(rid)))
        await redis.zadd(RIDERS_LAST_SEEN_KEY, {str(rid): utc_now().timestamp()})

        # Verify SKIP LOCKED: session 1 locks outbox row, session 2 skips it!
        async with factory() as s1, factory() as s2:
            batch1 = await OutboxRepository(s1).claim_pending_batch(limit=10)
            batch2 = await OutboxRepository(s2).claim_pending_batch(limit=10)
            assert any(e.id == outbox_id for e in batch1)
            assert all(e.id != outbox_id for e in batch2)
            await s1.rollback()

        # Verify PostgreSQL row-locked concurrent accept never exceeds capacity=1
        async def _accept(oid) -> str:
            async with factory() as sess:
                try:
                    await DispatchService(sess, redis=redis).accept_offer(
                        rider_id=rid, offer_id=oid, actor=r_actor
                    )
                    return "accepted"
                except Exception:
                    return "conflict"

        res = await asyncio.gather(_accept(oa_id), _accept(ob_id))
        assert res.count("accepted") == 1
        assert res.count("conflict") == 1

        async with factory() as check:
            r_row = await check.execute(text("SELECT active_order_count, capacity FROM riders WHERE id = :id"), {"id": rid})
            active, cap = r_row.one()
            assert active == 1 and active <= cap

        # Verify worker-restart offer expiry recovery using a fresh order_c
        async with factory() as seed2:
            order_c = Order(
                customer_id=cust.id,
                restaurant_id=rest.id,
                status=OrderStatus.READY,
                payment_status=PaymentStatus.CAPTURED,
                total=150,
                delivery_address="C",
                delivery_latitude=12.97,
                delivery_longitude=77.59,
            )
            seed2.add(order_c)
            await seed2.flush()
            expired_offer = RiderOffer(
                order_id=order_c.id,
                rider_id=rid,
                status=OfferStatus.PENDING,
                expires_at=utc_now() - timedelta(seconds=10),
            )
            seed2.add(expired_offer)
            await seed2.commit()
            exp_id = expired_offer.id

        async with factory() as sess_sweep:
            swept = await DispatchService(sess_sweep, redis=redis).sweep_expired_offers()
            assert swept >= 1

        async with factory() as check2:
            ref = await check2.get(RiderOffer, exp_id)
            assert ref is not None and ref.status == OfferStatus.EXPIRED
    finally:
        await redis.aclose()
        await eng.dispose()
