from __future__ import annotations

import json
import time
from typing import Any

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.core.security import decode_access_token
from app.core.webhook_security import build_signature_header
from app.services.location_service import RIDERS_GEO_KEY, RIDERS_LAST_SEEN_KEY
from tests.fake_redis import FakeRedis


@pytest.mark.asyncio
async def test_eval_actors_disabled_returns_404(client: AsyncClient) -> None:
    old = settings.ENABLE_EVAL_ENDPOINTS
    settings.ENABLE_EVAL_ENDPOINTS = False
    try:
        res = await client.post(
            "/api/eval/actors",
            json={
                "riders": 2,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 28.6139, "lng": 77.2090},
                "rider_capacity": 2,
            },
        )
        assert res.status_code == 404
        assert res.json()["error"]["code"] == "NOT_FOUND"
    finally:
        settings.ENABLE_EVAL_ENDPOINTS = old


@pytest.mark.asyncio
async def test_eval_actors_exact_contract_tokens_and_redis_init(
    client: AsyncClient,
    fake_redis: FakeRedis,
) -> None:
    old = settings.ENABLE_EVAL_ENDPOINTS
    settings.ENABLE_EVAL_ENDPOINTS = True
    try:
        payload = {
            "riders": 5,
            "restaurants": 2,
            "customers": 3,
            "near": {"lat": 28.6139, "lng": 77.2090},
            "rider_capacity": 3,
        }
        res = await client.post("/api/eval/actors", json=payload)
        assert res.status_code == 200, res.text
        data = res.json()

        assert set(data.keys()) == {"riders", "restaurants", "customers"}
        assert len(data["riders"]) == 5
        assert len(data["restaurants"]) == 2
        assert len(data["customers"]) == 3

        # Validate exact item shapes, capacities, JWTs & Redis GEO initialization
        for r in data["riders"]:
            assert set(r.keys()) == {"id", "token", "capacity"}
            assert r["capacity"] == 3
            claims = decode_access_token(r["token"])
            assert claims["role"] == "rider"
            pos = await fake_redis.geopos(RIDERS_GEO_KEY, r["id"])
            assert pos[0] is not None
            score = await fake_redis.zscore(RIDERS_LAST_SEEN_KEY, r["id"])
            assert score is not None

        for rest in data["restaurants"]:
            assert set(rest.keys()) == {"id", "token"}
            assert decode_access_token(rest["token"])["role"] == "restaurant"

        for cust in data["customers"]:
            assert set(cust.keys()) == {"id", "token"}
            assert decode_access_token(cust["token"])["role"] == "customer"

        # Verify generated tokens actually work against real protected endpoints!
        c = data["customers"][0]
        rest = data["restaurants"][0]
        r = data["riders"][0]

        order_res = await client.post(
            "/api/orders",
            json={
                "restaurant_id": rest["id"],
                "items": [{"menu_item_id": "item-1", "quantity": 1}],
                "delivery_address": "Eval Delivery St",
                "delivery_latitude": 28.6140,
                "delivery_longitude": 77.2100,
            },
            headers={"Authorization": f"Bearer {c['token']}", "Idempotency-Key": "eval-smoke-1"},
        )
        assert order_res.status_code == 201
        order_id = order_res.json()["id"]

        loc_res = await client.post(
            f"/api/riders/{r['id']}/location",
            json={"lat": 28.6145, "lng": 77.2095},
            headers={"Authorization": f"Bearer {r['token']}"},
        )
        assert loc_res.status_code == 200

        raw = json.dumps(
            {
                "id": "evt_eval_smoke_1",
                "type": "payment.succeeded",
                "data": {"order_id": order_id, "amount": 250.0},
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
        assert wh.status_code == 200

        # Repeated eval calls must be safe (no email/slug collisions)
        res2 = await client.post("/api/eval/actors", json=payload)
        assert res2.status_code == 200
    finally:
        settings.ENABLE_EVAL_ENDPOINTS = old
