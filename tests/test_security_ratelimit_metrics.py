from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.enums import OutboxStatus, UserRole
from app.models.outbox_event import OutboxEvent
from app.repositories.outbox_repository import OutboxRepository
from tests.conftest import auth_headers


@pytest.mark.asyncio
async def test_metrics_endpoint_prometheus_format(client: AsyncClient) -> None:
    await client.get("/health")
    res = await client.get("/metrics")
    assert res.status_code == 200
    assert "text/plain" in res.headers.get("content-type", "")
    text = res.text
    assert "tomato_http_requests_total" in text
    assert "tomato_http_request_duration_seconds" in text
    assert "JWT_SECRET_KEY" not in text
    assert "whsec_" not in text


@pytest.mark.asyncio
async def test_security_headers_and_correlation_id(client: AsyncClient) -> None:
    res = await client.get("/health", headers={"X-Request-ID": "trace-abc-123"})
    assert res.status_code == 200
    assert res.headers.get("X-Request-ID") == "trace-abc-123"
    assert res.headers.get("X-Content-Type-Options") == "nosniff"
    assert res.headers.get("X-Frame-Options") == "DENY"
    assert res.headers.get("Referrer-Policy") == "no-referrer"


@pytest.mark.asyncio
async def test_rate_limiting_enforced_with_standard_error(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    old_enabled = settings.RATE_LIMIT_ENABLED
    old_login_limit = settings.RATE_LIMIT_LOGIN
    settings.RATE_LIMIT_ENABLED = True
    settings.RATE_LIMIT_LOGIN = 2
    try:
        r1 = await client.post("/api/auth/login", json={"email": "customer1@example.com", "password": "bad"})
        r2 = await client.post("/api/auth/login", json={"email": "customer1@example.com", "password": "bad"})
        r3 = await client.post("/api/auth/login", json={"email": "customer1@example.com", "password": "bad"})
        assert r1.status_code == 401
        assert r2.status_code == 401
        assert r3.status_code == 429
        assert r3.json()["error"]["code"] == "RATE_LIMITED"
        assert "Retry-After" in r3.headers
    finally:
        settings.RATE_LIMIT_ENABLED = old_enabled
        settings.RATE_LIMIT_LOGIN = old_login_limit


@pytest.mark.asyncio
async def test_rider_location_rate_limit_allows_5s_pings(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    rider = seeded_actors["rider"]
    hdr = auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER)
    # 12 pings/min corresponds to 1 ping every 5s — must NEVER be blocked!
    for i in range(12):
        res = await client.post(
            f"/api/riders/{rider.id}/location",
            json={"lat": 12.93 + i * 0.0001, "lng": 77.62},
            headers=hdr,
        )
        assert res.status_code == 200


@pytest.mark.asyncio
async def test_outbox_exponential_backoff_dead_letter_and_admin_retry(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    old_max = settings.OUTBOX_MAX_ATTEMPTS
    settings.OUTBOX_MAX_ATTEMPTS = 3
    try:
        repo = OutboxRepository(db_session)
        evt = await repo.create(
            aggregate_type="order",
            aggregate_id=uuid4(),
            event_type="order.ready_for_dispatch",
            payload={"order_id": str(uuid4()), "attempt": 0},
            dedupe_key=f"dlq-test-{uuid4().hex}",
        )
        await db_session.commit()

        # Attempt 1 & 2 -> PENDING with next_retry_at set (exponential backoff)
        repo.record_publish_failure(evt, RuntimeError("Redis timeout 1"))
        assert evt.status == OutboxStatus.PENDING
        assert evt.attempts == 1
        assert evt.next_retry_at is not None

        repo.record_publish_failure(evt, RuntimeError("Redis timeout 2"))
        assert evt.status == OutboxStatus.PENDING
        assert evt.attempts == 2

        # Attempt 3 -> dead-letter FAILED
        repo.record_publish_failure(evt, RuntimeError("Redis timeout 3"))
        assert evt.status == OutboxStatus.FAILED
        assert evt.attempts == 3
        await db_session.commit()

        # Non-admin denied
        deny = await client.get(
            "/api/admin/outbox/failed",
            headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
        )
        assert deny.status_code == 403

        # Admin sees failed event
        admin_hdr = auth_headers(seeded_actors["admin_user"].id, UserRole.ADMIN)
        listing = await client.get("/api/admin/outbox/failed", headers=admin_hdr)
        assert listing.status_code == 200
        assert any(item["id"] == str(evt.id) and item["status"] == "FAILED" for item in listing.json())

        # Admin replays dead-letter event back to PENDING
        replay = await client.post(f"/api/admin/outbox/{evt.id}/retry", headers=admin_hdr)
        assert replay.status_code == 200
        assert replay.json()["status"] == "PENDING"
        assert replay.json()["attempts"] == 0
    finally:
        settings.OUTBOX_MAX_ATTEMPTS = old_max


@pytest.mark.asyncio
async def test_simulator_smoke_correctness() -> None:
    from scripts.simulate_delivery import run_simulation

    summary = await run_simulation(
        num_orders=20,
        num_riders=10,
        num_restaurants=3,
        num_customers=5,
        rider_capacity=2,
        reject_rate=0.1,
    )
    assert summary["orders_total"] == 20
    assert summary["orders_completed"] > 0
    assert summary["capacity_violations"] == 0
    assert summary["duplicate_assignments"] == 0
