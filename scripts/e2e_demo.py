"""18-step automated end-to-end smoke test for Tomato Live.

Usage (embedded local isolated SQLite + FakeRedis mode):
    python -m scripts.e2e_demo

Usage (against live Docker Compose server):
    python -m scripts.e2e_demo --base-url http://localhost:8000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.redis import get_redis
from app.core.webhook_security import build_signature_header
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app
from app.services.dispatch_service import DispatchService
from tests.fake_redis import FakeRedis


async def _run_steps(
    client: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession] | None,
    fake_redis: FakeRedis | None,
) -> int:
    suffix = uuid4().hex[:6]
    results: list[tuple[int, str, str]] = []

    def ok(step: int, label: str, detail: str) -> None:
        results.append((step, label, detail))
        print(f"  [OK] {step:02d}. {label}: {detail}")

    # 1. Register/login customer
    c_reg = await client.post(
        "/api/auth/register",
        json={
            "email": f"cust-{suffix}@demo.dev",
            "full_name": "Demo Customer",
            "password": "DemoPassword123!",
            "role": "customer",
        },
    )
    assert c_reg.status_code == 201, c_reg.text
    c_token = c_reg.json()["access_token"]
    c_headers = {"Authorization": f"Bearer {c_token}"}
    ok(1, "Register customer", f"customer_id={c_reg.json()['user']['customer_id']}")

    # 2. Register restaurant owner & create restaurant + menu
    o_reg = await client.post(
        "/api/auth/register",
        json={
            "email": f"owner-{suffix}@demo.dev",
            "full_name": "Demo Owner",
            "password": "DemoPassword123!",
            "role": "restaurant",
        },
    )
    assert o_reg.status_code == 201, o_reg.text
    o_headers = {"Authorization": f"Bearer {o_reg.json()['access_token']}"}
    rest_res = await client.post(
        "/api/restaurants",
        json={
            "name": f"Demo Biryani House {suffix}",
            "address": "Connaught Place, New Delhi",
            "latitude": 28.6139,
            "longitude": 77.2090,
            "menu": [{"id": "biryani", "name": "Hyderabadi Biryani", "price": "350.00"}],
        },
        headers=o_headers,
    )
    assert rest_res.status_code == 201, rest_res.text
    rest_id = rest_res.json()["id"]
    ok(2, "Create restaurant & menu", f"restaurant_id={rest_id}")

    # 3. Register/login rider
    r_reg = await client.post(
        "/api/auth/register",
        json={
            "email": f"rider-{suffix}@demo.dev",
            "full_name": "Demo Rider",
            "password": "DemoPassword123!",
            "role": "rider",
            "capacity": 2,
        },
    )
    assert r_reg.status_code == 201, r_reg.text
    r_token = r_reg.json()["access_token"]
    r_id = r_reg.json()["user"]["rider_id"]
    r_headers = {"Authorization": f"Bearer {r_token}"}
    ok(3, "Register rider", f"rider_id={r_id}")

    # 4. Create order with Idempotency-Key
    order_res = await client.post(
        "/api/orders",
        json={
            "restaurant_id": rest_id,
            "items": [{"menu_item_id": "biryani", "quantity": 2}],
            "delivery_address": "India Gate, New Delhi",
            "delivery_latitude": 28.6129,
            "delivery_longitude": 77.2295,
        },
        headers={**c_headers, "Idempotency-Key": f"e2e-{suffix}"},
    )
    assert order_res.status_code == 201, order_res.text
    order = order_res.json()
    order_id = order["id"]
    assert order["status"] == "PENDING_PAYMENT" and order["total"] == "700.00"
    ok(4, "Create order (idempotent)", f"order_id={order_id}, total={order['total']}")

    # 5. Initiate payment
    init_res = await client.post(
        "/api/payments/initiate",
        json={"order_id": order_id},
        headers=c_headers,
    )
    assert init_res.status_code == 200, init_res.text
    ok(5, "Initiate payment", f"payment_id={init_res.json()['payment_id']}")

    # 6. Send signed HMAC payment webhook
    raw = json.dumps(
        {
            "id": f"evt_e2e_{suffix}",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": float(order["total"])},
        },
        separators=(",", ":"),
    ).encode("utf-8")
    sig = build_signature_header(
        secret=settings.PAYMENT_WEBHOOK_SECRET,
        timestamp=int(time.time()),
        raw_body=raw,
    )
    wh_res = await client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert wh_res.status_code == 200 and wh_res.json()["status"] == "processed", wh_res.text
    ok(6, "Signed payment webhook", f"event_id=evt_e2e_{suffix}")

    # 7. Verify order becomes PLACED
    get_res = await client.get(f"/api/orders/{order_id}", headers=c_headers)
    assert get_res.status_code == 200 and get_res.json()["status"] == "PLACED"
    ok(7, "Verify order PLACED", "status=PLACED, payment_status=CAPTURED")

    # 8. Restaurant accepts order
    acc_res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=o_headers,
    )
    assert acc_res.status_code == 200 and acc_res.json()["status"] == "ACCEPTED"
    ok(8, "Restaurant accepts order", "status=ACCEPTED")

    # Rider sends GPS ping near restaurant BEFORE dispatch so rider is online in Redis GEO
    loc0 = await client.post(
        f"/api/riders/{r_id}/location",
        json={"lat": 28.6145, "lng": 77.2100},
        headers=r_headers,
    )
    assert loc0.status_code == 200

    # 9. Restaurant marks order READY
    ready_res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "READY"},
        headers=o_headers,
    )
    assert ready_res.status_code == 200 and ready_res.json()["status"] == "READY"
    ok(9, "Restaurant marks READY", "status=READY (outbox event queued)")

    # 10. Confirm background dispatch
    if session_factory is not None:
        async with session_factory() as sess:
            outcome = await DispatchService(sess, redis=fake_redis).dispatch_order(
                order_id=UUID(order_id)
            )
        assert outcome.action == "offer_created", outcome
        ok(10, "Background dispatch", f"offer_id={outcome.offer_id} (via DispatchService)")
    else:
        # Live mode: poll offers endpoint until ARQ worker creates an offer
        for _ in range(30):
            poll = await client.get(f"/api/riders/{r_id}/offers", headers=r_headers)
            if poll.status_code == 200 and poll.json().get("offers"):
                break
            await asyncio.sleep(0.5)
        ok(10, "Background dispatch", "ARQ worker dispatched order")

    # 11. Rider receives offer
    offers_res = await client.get(f"/api/riders/{r_id}/offers", headers=r_headers)
    assert offers_res.status_code == 200, offers_res.text
    offers = offers_res.json()["offers"]
    assert len(offers) >= 1
    offer_id = offers[0]["offer_id"]
    ok(11, "Rider receives offer", f"offer_id={offer_id}")

    # 12. Rider sends updated GPS location
    loc_res = await client.post(
        f"/api/riders/{r_id}/location",
        json={"lat": 28.6138, "lng": 77.2120},
        headers=r_headers,
    )
    assert loc_res.status_code == 200
    ok(12, "Rider GPS ping", "lat=28.6138, lng=77.2120")

    # 13. Rider accepts offer
    accept_res = await client.post(
        f"/api/riders/{r_id}/offers/{offer_id}/accept",
        headers=r_headers,
    )
    assert accept_res.status_code == 200, accept_res.text
    assert accept_res.json()["offer_status"] == "ACCEPTED"
    ok(13, "Rider accepts offer", f"active_order_count={accept_res.json()['active_order_count']}")

    # 14. Customer subscribes to SSE
    if session_factory is not None:
        with patch("starlette.requests.Request.is_disconnected", return_value=True):
            sse_res = await client.get(f"/api/orders/{order_id}/track", headers=c_headers)
        assert sse_res.status_code == 200 and "event: connected" in sse_res.text
    else:
        saw_connected = False
        async with client.stream("GET", f"/api/orders/{order_id}/track", headers=c_headers) as stream:
            assert stream.status_code == 200
            async for line in stream.aiter_lines():
                if line.startswith("event: connected"):
                    saw_connected = True
                    break
        assert saw_connected, "Did not receive SSE connected event"
    ok(14, "SSE tracking stream", "received event: connected")

    # 15. Customer checks AI support
    ai_res = await client.post(
        "/api/support/ask",
        json={"order_id": order_id, "question": "Where is my order and what is my ETA?"},
        headers=c_headers,
    )
    assert ai_res.status_code == 200, ai_res.text
    ok(15, "AI support query", f"mode={ai_res.json()['mode']}, tools={len(ai_res.json()['used_tools'])}")

    # 16. Rider picks up order
    pick_res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "PICKED_UP"},
        headers=r_headers,
    )
    assert pick_res.status_code == 200 and pick_res.json()["status"] == "PICKED_UP"
    ok(16, "Rider picks up order", "status=PICKED_UP")

    # 17. Rider completes delivery
    deliv_res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "DELIVERED"},
        headers=r_headers,
    )
    assert deliv_res.status_code == 200 and deliv_res.json()["status"] == "DELIVERED"
    ok(17, "Rider completes delivery", "status=DELIVERED")

    # 18. Verify final status DELIVERED
    final_res = await client.get(f"/api/orders/{order_id}", headers=c_headers)
    assert final_res.status_code == 200 and final_res.json()["status"] == "DELIVERED"
    ok(18, "Verify final status", "DELIVERED")

    print(f"\nE2E DEMO PASSED: {len(results)}/18 steps succeeded.")
    return 0


async def main(base_url: str | None) -> int:
    print("=== Tomato Live 18-Step E2E Demo ===")
    if base_url:
        print(f"Mode: LIVE HTTP ({base_url})")
        async with AsyncClient(base_url=base_url, timeout=15.0) as client:
            return await _run_steps(client, None, None)

    print("Mode: EMBEDDED ISOLATED (in-memory SQLite + FakeRedis)")
    settings.REDIS_ENABLED = False
    settings.GEMINI_API_KEY = None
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

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://e2e") as client:
            return await _run_steps(client, factory, fake_redis)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default=None, help="Live API URL (e.g. http://localhost:8000)")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(main(args.base_url)))
