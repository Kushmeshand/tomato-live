"""Public deployment smoke test for Tomato Live (e.g., Render URL).

Usage:
    python -m scripts.smoke_test_deployment --base-url https://your-service.onrender.com
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time

from httpx import AsyncClient

from app.core.webhook_security import build_signature_header


async def run_smoke(base_url: str, webhook_secret: str) -> int:
    base = base_url.rstrip("/")
    async with AsyncClient(base_url=base, timeout=30.0) as client:
        # 1. Health & docs
        h = await client.get("/health")
        print(f"GET /health -> {h.status_code} {h.text}")
        assert h.status_code == 200

        d = await client.get("/docs")
        print(f"GET /docs -> {d.status_code}")
        assert d.status_code == 200

        # 2. Eval actors
        ev = await client.post(
            "/api/eval/actors",
            json={
                "riders": 2,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 28.6139, "lng": 77.2090},
                "rider_capacity": 2,
            },
        )
        print(f"POST /api/eval/actors -> {ev.status_code}")
        assert ev.status_code == 200, ev.text
        actors = ev.json()
        rider = actors["riders"][0]
        rest = actors["restaurants"][0]
        cust = actors["customers"][0]
        r_hdr = {"Authorization": f"Bearer {rider['token']}"}
        o_hdr = {"Authorization": f"Bearer {rest['token']}"}
        c_hdr = {"Authorization": f"Bearer {cust['token']}"}

        # 3. Order creation
        order_res = await client.post(
            "/api/orders",
            json={
                "restaurant_id": rest["id"],
                "items": [{"menu_item_id": "item-1", "quantity": 1}],
                "delivery_address": "Smoke Test Addr",
                "delivery_latitude": 28.6145,
                "delivery_longitude": 77.2100,
            },
            headers={**c_hdr, "Idempotency-Key": f"smoke-{int(time.time())}"},
        )
        print(f"POST /api/orders -> {order_res.status_code}")
        assert order_res.status_code == 201, order_res.text
        order = order_res.json()
        oid = order["id"]

        # 4. Signed webhook
        raw = json.dumps(
            {
                "id": f"evt_smoke_{int(time.time() * 1000)}",
                "type": "payment.succeeded",
                "data": {"order_id": oid, "amount": float(order["total"])},
            },
            separators=(",", ":"),
        ).encode("utf-8")
        sig = build_signature_header(secret=webhook_secret, timestamp=int(time.time()), raw_body=raw)
        wh = await client.post(
            "/api/payments/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "X-Signature": sig},
        )
        print(f"POST /api/payments/webhook -> {wh.status_code} {wh.text}")
        assert wh.status_code == 200

        # 5. Rider GPS ping & offers
        loc = await client.post(
            f"/api/riders/{rider['id']}/location",
            json={"lat": 28.6139, "lng": 77.2090},
            headers=r_hdr,
        )
        print(f"POST /api/riders/{{id}}/location -> {loc.status_code}")
        assert loc.status_code == 200

        await client.post(f"/api/orders/{oid}/status", json={"status": "ACCEPTED"}, headers=o_hdr)
        await client.post(f"/api/orders/{oid}/status", json={"status": "READY"}, headers=o_hdr)

        offers = await client.get(f"/api/riders/{rider['id']}/offers", headers=r_hdr)
        print(f"GET /api/riders/{{id}}/offers -> {offers.status_code} {offers.text}")
        assert offers.status_code == 200

        # 6. SSE tracking (read initial connected frame)
        async with client.stream("GET", f"/api/orders/{oid}/track", headers=c_hdr) as stream:
            print(f"GET /api/orders/{{id}}/track -> {stream.status_code}")
            assert stream.status_code == 200
            async for line in stream.aiter_lines():
                if line.startswith("event: connected"):
                    print("SSE received: event: connected")
                    break

        # 7. AI support endpoint
        ai = await client.post(
            "/api/support/ask",
            json={"order_id": oid, "question": "Where is my order?"},
            headers=c_hdr,
        )
        print(f"POST /api/support/ask -> {ai.status_code}")
        assert ai.status_code == 200

    print("\nALL PUBLIC SMOKE TESTS PASSED!")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--webhook-secret", default="whsec_aiopen_r2_test")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run_smoke(args.base_url, args.webhook_secret)))
