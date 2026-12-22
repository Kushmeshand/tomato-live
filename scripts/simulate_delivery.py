"""Delivery load simulator exercising actual Tomato Live APIs and DispatchService.

Usage (embedded local benchmark mode — SQLite + FakeRedis):
    python -m scripts.simulate_delivery --orders 200 --riders 100 --restaurants 10 --customers 50

Usage (against live Docker Compose server):
    python -m scripts.simulate_delivery --base-url http://localhost:8000 --orders 200 --riders 100
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import time
from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID

from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.redis import get_redis
from app.core.webhook_security import build_signature_header
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app
from app.models.enums import OfferStatus
from app.models.rider import Rider
from app.models.rider_offer import RiderOffer
from app.services.dispatch_service import DispatchService
from tests.fake_redis import FakeRedis


async def run_simulation(
    *,
    num_orders: int,
    num_riders: int,
    num_restaurants: int,
    num_customers: int,
    rider_capacity: int,
    reject_rate: float,
    base_url: str | None = None,
) -> dict[str, Any]:
    rng = random.Random(42)
    origin_lat, origin_lng = 28.6139, 77.2090

    started_total = time.perf_counter()
    engine = None
    factory = None
    fake_redis = None

    if base_url is None:
        settings.ENABLE_EVAL_ENDPOINTS = True
        settings.REDIS_ENABLED = False
        settings.RATE_LIMIT_ENABLED = False
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(engine.sync_engine, "connect")
        def _fk(conn: Any, _rec: Any) -> None:
            cur = conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
        fake_redis = FakeRedis()
        app = create_app()

        async def _db_override() -> AsyncGenerator[AsyncSession, None]:
            async with factory() as sess:
                yield sess

        async def _redis_override() -> FakeRedis:
            return fake_redis

        app.dependency_overrides[get_db] = _db_override
        app.dependency_overrides[get_redis] = _redis_override
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://sim")
    else:
        client = AsyncClient(base_url=base_url, timeout=30.0)

    dispatch_latencies_ms: list[float] = []
    unassigned_orders = 0
    completed_orders = 0
    rejected_offers = 0
    accepted_offers = 0

    try:
        # 1. Create real actors via POST /api/eval/actors
        actors_res = await client.post(
            "/api/eval/actors",
            json={
                "riders": num_riders,
                "restaurants": num_restaurants,
                "customers": num_customers,
                "near": {"lat": origin_lat, "lng": origin_lng},
                "rider_capacity": rider_capacity,
            },
        )
        assert actors_res.status_code == 200, actors_res.text
        actors = actors_res.json()
        riders = actors["riders"]
        restaurants = actors["restaurants"]
        customers = actors["customers"]

        # 2. Simulate moving rider GPS pings via POST /api/riders/{id}/location
        for r in riders:
            await client.post(
                f"/api/riders/{r['id']}/location",
                json={
                    "lat": origin_lat + rng.uniform(-0.015, 0.015),
                    "lng": origin_lng + rng.uniform(-0.015, 0.015),
                },
                headers={"Authorization": f"Bearer {r['token']}"},
            )

        rider_by_id = {r["id"]: r for r in riders}

        # 3. Create, pay (signed webhook), accept, mark READY, dispatch, accept/reject, deliver
        for i in range(num_orders):
            cust = customers[i % len(customers)]
            rest = restaurants[i % len(restaurants)]
            c_hdr = {"Authorization": f"Bearer {cust['token']}"}
            o_hdr = {"Authorization": f"Bearer {rest['token']}"}

            order_res = await client.post(
                "/api/orders",
                json={
                    "restaurant_id": rest["id"],
                    "items": [{"menu_item_id": "item-1", "quantity": 1}],
                    "delivery_address": f"Sim Block {i}",
                    "delivery_latitude": origin_lat + rng.uniform(-0.02, 0.02),
                    "delivery_longitude": origin_lng + rng.uniform(-0.02, 0.02),
                },
                headers={**c_hdr, "Idempotency-Key": f"sim-order-{i}"},
            )
            assert order_res.status_code == 201, order_res.text
            order = order_res.json()
            oid = order["id"]

            raw = json.dumps(
                {
                    "id": f"evt_sim_{i}",
                    "type": "payment.succeeded",
                    "data": {"order_id": oid, "amount": float(order["total"])},
                },
                separators=(",", ":"),
            ).encode("utf-8")
            sig = build_signature_header(
                secret=settings.PAYMENT_WEBHOOK_SECRET,
                timestamp=int(time.time()),
                raw_body=raw,
            )
            wh = await client.post(
                "/api/payments/webhook",
                content=raw,
                headers={"Content-Type": "application/json", "X-Signature": sig},
            )
            assert wh.status_code == 200, wh.text

            await client.post(f"/api/orders/{oid}/status", json={"status": "ACCEPTED"}, headers=o_hdr)
            await client.post(f"/api/orders/{oid}/status", json={"status": "READY"}, headers=o_hdr)

            # Dispatch & simulate optional rejection/retry
            t0 = time.perf_counter()
            assigned_rider = None
            for _attempt in range(3):
                if factory is not None:
                    async with factory() as sess:
                        outcome = await DispatchService(sess, redis=fake_redis).dispatch_order(
                            order_id=UUID(oid)
                        )
                    if outcome.action != "offer_created" or outcome.rider_id is None or outcome.offer_id is None:
                        break
                    r_id = str(outcome.rider_id)
                    offer_id = str(outcome.offer_id)
                else:
                    # Live mode: poll offers from nearest riders
                    r_id = ""
                    offer_id = ""
                    for _ in range(10):
                        for cand in riders:
                            pr = await client.get(
                                f"/api/riders/{cand['id']}/offers",
                                headers={"Authorization": f"Bearer {cand['token']}"},
                            )
                            if pr.status_code == 200 and pr.json().get("offers"):
                                r_id = cand["id"]
                                offer_id = pr.json()["offers"][0]["offer_id"]
                                break
                        if offer_id:
                            break
                        await asyncio.sleep(0.2)
                    if not offer_id:
                        break

                r_tok = rider_by_id[r_id]["token"]
                r_hdr = {"Authorization": f"Bearer {r_tok}"}

                if rng.random() < reject_rate:
                    await client.post(f"/api/riders/{r_id}/offers/{offer_id}/reject", headers=r_hdr)
                    rejected_offers += 1
                    continue

                acc = await client.post(f"/api/riders/{r_id}/offers/{offer_id}/accept", headers=r_hdr)
                if acc.status_code == 200:
                    accepted_offers += 1
                    assigned_rider = (r_id, r_hdr)
                    dispatch_latencies_ms.append((time.perf_counter() - t0) * 1000)
                    break

            if assigned_rider is None:
                unassigned_orders += 1
                continue

            _rid, r_hdr = assigned_rider
            await client.post(f"/api/orders/{oid}/status", json={"status": "PICKED_UP"}, headers=r_hdr)
            deliv = await client.post(f"/api/orders/{oid}/status", json={"status": "DELIVERED"}, headers=r_hdr)
            if deliv.status_code == 200:
                completed_orders += 1

        # 4. Audit DB invariants (capacity violations & duplicate ACCEPTED assignments)
        capacity_violations = 0
        duplicate_assignments = 0
        if factory is not None:
            async with factory() as sess:
                bad_cap = await sess.execute(
                    select(func.count()).select_from(Rider).where(Rider.active_order_count > Rider.capacity)
                )
                capacity_violations = int(bad_cap.scalar() or 0)
                dup_q = await sess.execute(
                    select(RiderOffer.order_id, func.count())
                    .where(RiderOffer.status == OfferStatus.ACCEPTED)
                    .group_by(RiderOffer.order_id)
                    .having(func.count() > 1)
                )
                duplicate_assignments = len(dup_q.all())

        elapsed = time.perf_counter() - started_total
        sorted_lats = sorted(dispatch_latencies_ms)
        p50 = statistics.median(sorted_lats) if sorted_lats else 0.0
        p95 = sorted_lats[int(len(sorted_lats) * 0.95) - 1] if len(sorted_lats) >= 1 else 0.0

        summary = {
            "mode": "live_http" if base_url else "embedded_sqlite_fakeredis",
            "orders_total": num_orders,
            "riders_total": num_riders,
            "orders_completed": completed_orders,
            "orders_unassigned": unassigned_orders,
            "offers_accepted": accepted_offers,
            "offers_rejected": rejected_offers,
            "capacity_violations": capacity_violations,
            "duplicate_assignments": duplicate_assignments,
            "dispatch_latency_p50_ms": round(p50, 2),
            "dispatch_latency_p95_ms": round(p95, 2),
            "dispatch_latency_max_ms": round(max(sorted_lats), 2) if sorted_lats else 0.0,
            "total_elapsed_seconds": round(elapsed, 2),
        }
        print(json.dumps(summary, indent=2))
        return summary
    finally:
        await client.aclose()
        if engine is not None:
            await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--orders", type=int, default=200)
    parser.add_argument("--riders", type=int, default=100)
    parser.add_argument("--restaurants", type=int, default=10)
    parser.add_argument("--customers", type=int, default=50)
    parser.add_argument("--capacity", type=int, default=2)
    parser.add_argument("--reject-rate", type=float, default=0.1)
    parser.add_argument("--base-url", default=None)
    args = parser.parse_args()
    asyncio.run(
        run_simulation(
            num_orders=args.orders,
            num_riders=args.riders,
            num_restaurants=args.restaurants,
            num_customers=args.customers,
            rider_capacity=args.capacity,
            reject_rate=args.reject_rate,
            base_url=args.base_url,
        )
    )
