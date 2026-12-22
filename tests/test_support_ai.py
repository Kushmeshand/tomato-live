from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.enums import OfferStatus, OrderStatus, PaymentStatus, UserRole
from app.models.mixins import utc_now
from app.models.order import Order
from app.models.rider_offer import RiderOffer
from app.services.delay_service import DelayCategory, classify_order_delay
from tests.conftest import auth_headers, mark_order_paid_and_placed


async def _create_order(client: AsyncClient, actors: dict[str, Any], key: str) -> str:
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
    return res.json()["id"]


@pytest.mark.asyncio
async def test_support_unknown_and_unauthorized_order(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    missing = await client.post(
        "/api/support/ask",
        json={"order_id": str(uuid4()), "question": "Where is my order?"},
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert missing.status_code == 404

    order_id = await _create_order(client, seeded_actors, "ai-auth-1")
    unauth = await client.post(
        "/api/support/ask",
        json={"order_id": order_id, "question": "Where is my order?"},
        headers=auth_headers(seeded_actors["other_customer_user"].id, UserRole.CUSTOMER),
    )
    assert unauth.status_code == 403


@pytest.mark.asyncio
async def test_support_fallback_grounded_no_invented_data(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    old_key = settings.GEMINI_API_KEY
    settings.GEMINI_API_KEY = None
    try:
        order_id = await _create_order(client, seeded_actors, "ai-fallback-1")
        res = await client.post(
            "/api/support/ask",
            json={"order_id": order_id, "question": "Where is my order and what is my ETA?"},
            headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
        )
        assert res.status_code == 200
        body = res.json()
        assert body["mode"] == "fallback"
        assert "PENDING_PAYMENT" in body["answer"]
        assert "No rider is currently assigned" in body["answer"]
        assert "unavailable" in body["answer"].lower()
        assert "get_order_details" in body["used_tools"]
        assert "calculate_current_eta" in body["used_tools"]

        # Verify assigned rider WITHOUT live GPS never fabricates coordinates
        await mark_order_paid_and_placed(
            db_session,
            UUID(order_id),
            rider_id=seeded_actors["rider"].id,
            status=OrderStatus.PICKED_UP,
        )
        seeded_actors["rider"].current_latitude = None
        seeded_actors["rider"].current_longitude = None
        await db_session.commit()

        res2 = await client.post(
            "/api/support/ask",
            json={"order_id": order_id, "question": "Has my rider been assigned?"},
            headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
        )
        assert res2.status_code == 200
        assert "unavailable" in res2.json()["answer"].lower()
        assert "PICKED_UP" in res2.json()["answer"]
    finally:
        settings.GEMINI_API_KEY = old_key


@pytest.mark.asyncio
async def test_support_gemini_failure_falls_back_gracefully(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    old_key = settings.GEMINI_API_KEY
    settings.GEMINI_API_KEY = "fake-test-gemini-key"
    orig_post = __import__("httpx").AsyncClient.post

    async def _selective_post(self: Any, url: Any, *args: Any, **kwargs: Any) -> Any:
        if "generativelanguage.googleapis.com" in str(url):
            raise RuntimeError("Gemini down")
        return await orig_post(self, url, *args, **kwargs)

    try:
        order_id = await _create_order(client, seeded_actors, "ai-gem-fail-1")
        with patch("httpx.AsyncClient.post", new=_selective_post):
            res = await client.post(
                "/api/support/ask",
                json={"order_id": order_id, "question": "Why is my order late?"},
                headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
            )
        assert res.status_code == 200
        body = res.json()
        assert body["mode"] == "fallback"
        assert "PENDING_PAYMENT" in body["answer"]
    finally:
        settings.GEMINI_API_KEY = old_key


@pytest.mark.asyncio
async def test_support_gemini_function_calling_loop(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    old_key = settings.GEMINI_API_KEY
    settings.GEMINI_API_KEY = "fake-test-gemini-key"
    orig_post = __import__("httpx").AsyncClient.post
    call_count = 0

    class _FakeResp:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    async def _selective_post(self: Any, url: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal call_count
        if "generativelanguage.googleapis.com" not in str(url):
            return await orig_post(self, url, *args, **kwargs)
        call_count += 1
        if call_count == 1:
            return _FakeResp(
                {
                    "candidates": [
                        {
                            "content": {
                                "parts": [{"functionCall": {"name": "get_order_details", "args": {}}}]
                            }
                        }
                    ]
                }
            )
        return _FakeResp(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": "Your order is currently PENDING_PAYMENT and has not been assigned a rider yet."
                                }
                            ]
                        }
                    }
                ]
            }
        )

    try:
        order_id = await _create_order(client, seeded_actors, "ai-gem-tool-1")
        with patch("httpx.AsyncClient.post", new=_selective_post):
            res = await client.post(
                "/api/support/ask",
                json={"order_id": order_id, "question": "What is my order status?"},
                headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
            )
        assert res.status_code == 200
        body = res.json()
        assert body["mode"] == "gemini"
        assert "get_order_details" in body["used_tools"]
        assert "PENDING_PAYMENT" in body["answer"]
        assert call_count == 2
    finally:
        settings.GEMINI_API_KEY = old_key


def test_delay_classification_all_categories() -> None:
    now = utc_now()

    def _order(**kwargs: Any) -> Order:
        defaults: dict[str, Any] = {
            "id": uuid4(),
            "customer_id": uuid4(),
            "restaurant_id": uuid4(),
            "rider_id": None,
            "status": OrderStatus.PENDING_PAYMENT,
            "payment_status": PaymentStatus.PENDING,
            "total": 100,
            "created_at": now - timedelta(minutes=1),
            "dispatch_attempts": 0,
        }
        defaults.update(kwargs)
        return Order(**defaults)

    # PAYMENT_DELAY
    d_pay = classify_order_delay(order=_order(payment_status=PaymentStatus.FAILED), offers=[], rider_last_seen=None, now=now)
    assert d_pay.category == DelayCategory.PAYMENT_DELAY

    # NO_RIDER_AVAILABLE
    d_none = classify_order_delay(
        order=_order(status=OrderStatus.READY, ready_at=now - timedelta(minutes=10), dispatch_attempts=3),
        offers=[],
        rider_last_seen=None,
        now=now,
    )
    assert d_none.category == DelayCategory.NO_RIDER_AVAILABLE

    # RIDER_ASSIGNMENT_DELAY
    expired_offer = RiderOffer(id=uuid4(), order_id=uuid4(), rider_id=uuid4(), status=OfferStatus.EXPIRED, expires_at=now)
    d_assign = classify_order_delay(
        order=_order(status=OrderStatus.READY, ready_at=now - timedelta(minutes=6), dispatch_attempts=1),
        offers=[expired_offer],
        rider_last_seen=None,
        now=now,
    )
    assert d_assign.category == DelayCategory.RIDER_ASSIGNMENT_DELAY

    # RESTAURANT_PREPARATION_DELAY
    d_prep = classify_order_delay(
        order=_order(status=OrderStatus.ACCEPTED, accepted_at=now - timedelta(minutes=30)),
        offers=[],
        rider_last_seen=None,
        now=now,
    )
    assert d_prep.category == DelayCategory.RESTAURANT_PREPARATION_DELAY

    # RIDER_LOCATION_STALE
    d_stale = classify_order_delay(
        order=_order(status=OrderStatus.PICKED_UP, rider_id=uuid4(), picked_up_at=now - timedelta(minutes=5)),
        offers=[],
        rider_last_seen=now - timedelta(seconds=120),
        now=now,
    )
    assert d_stale.category == DelayCategory.RIDER_LOCATION_STALE

    # DELIVERY_DELAY
    d_deliv = classify_order_delay(
        order=_order(status=OrderStatus.PICKED_UP, rider_id=uuid4(), picked_up_at=now - timedelta(minutes=45)),
        offers=[],
        rider_last_seen=now - timedelta(seconds=5),
        now=now,
    )
    assert d_deliv.category == DelayCategory.DELIVERY_DELAY

    # UNKNOWN (healthy on-track order)
    d_ok = classify_order_delay(
        order=_order(status=OrderStatus.ACCEPTED, accepted_at=now - timedelta(minutes=2)),
        offers=[],
        rider_last_seen=None,
        now=now,
    )
    assert d_ok.category == DelayCategory.UNKNOWN
