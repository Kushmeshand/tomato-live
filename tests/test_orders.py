from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from app.models.enums import UserRole
from tests.conftest import auth_headers


def _order_payload(restaurant_id: str, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "restaurant_id": restaurant_id,
        "items": [
            {"menu_item_id": "butter-chicken", "quantity": 2},
            {"menu_item_id": "garlic-naan", "quantity": 3},
        ],
        "delivery_address": "100 Feet Road, Indiranagar, Bengaluru",
        "delivery_latitude": 12.9716,
        "delivery_longitude": 77.5946,
        "notes": "Less spicy please",
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
async def test_create_order_success_and_server_side_total(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    customer = seeded_actors["customer_user"]
    restaurant = seeded_actors["restaurant"]

    # Client deliberately tries to spoof total=1.00 and item unit_price=0.01
    payload = _order_payload(
        str(restaurant.id),
        total="1.00",
        items=[
            {"menu_item_id": "butter-chicken", "quantity": 2, "price": "0.01"},
            {"menu_item_id": "garlic-naan", "quantity": 3, "unit_price": "0.01"},
        ],
    )
    headers = {
        **auth_headers(customer.id, UserRole.CUSTOMER),
        "Idempotency-Key": "order-key-001",
    }

    res = await client.post("/api/orders", json=payload, headers=headers)
    assert res.status_code == 201
    assert res.headers.get("X-Idempotency-Replayed") == "false"

    body = res.json()
    assert body["id"]
    assert body["status"] == "PENDING_PAYMENT"
    assert body["payment_status"] == "PENDING"
    # Expected: (2 * 320.00) + (3 * 75.50) = 640.00 + 226.50 = 866.50
    assert body["total"] == "866.50"
    assert len(body["items"]) == 2


@pytest.mark.asyncio
async def test_create_order_requires_idempotency_key(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    res = await client.post(
        "/api/orders",
        json=_order_payload(str(seeded_actors["restaurant"].id)),
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "MISSING_IDEMPOTENCY_KEY"


@pytest.mark.asyncio
async def test_duplicate_idempotency_key_returns_original_order(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    headers = {
        **auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
        "Idempotency-Key": "idem-replay-123",
    }
    payload = _order_payload(str(seeded_actors["restaurant"].id))

    first = await client.post("/api/orders", json=payload, headers=headers)
    assert first.status_code == 201
    assert first.headers.get("X-Idempotency-Replayed") == "false"

    # Re-sending exact same semantic payload with items in reversed order must also replay
    reversed_payload = dict(payload)
    reversed_payload["items"] = list(reversed(payload["items"]))
    second = await client.post("/api/orders", json=reversed_payload, headers=headers)
    assert second.status_code == 201
    assert second.headers.get("X-Idempotency-Replayed") == "true"
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["total"] == first.json()["total"]


@pytest.mark.asyncio
async def test_same_idempotency_key_different_payload_returns_409(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    headers = {
        **auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
        "Idempotency-Key": "idem-conflict-999",
    }
    restaurant_id = str(seeded_actors["restaurant"].id)

    first = await client.post("/api/orders", json=_order_payload(restaurant_id), headers=headers)
    assert first.status_code == 201

    different_payload = _order_payload(
        restaurant_id,
        items=[{"menu_item_id": "butter-chicken", "quantity": 5}],
    )
    second = await client.post("/api/orders", json=different_payload, headers=headers)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


@pytest.mark.asyncio
async def test_create_order_rejects_unavailable_or_unknown_items(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    headers = {
        **auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
        "Idempotency-Key": "idem-unavailable",
    }
    restaurant_id = str(seeded_actors["restaurant"].id)

    unavail_res = await client.post(
        "/api/orders",
        json=_order_payload(restaurant_id, items=[{"menu_item_id": "sold-out-lassi", "quantity": 1}]),
        headers=headers,
    )
    assert unavail_res.status_code == 400
    assert unavail_res.json()["error"]["code"] == "MENU_ITEM_UNAVAILABLE"

    unknown_res = await client.post(
        "/api/orders",
        json=_order_payload(restaurant_id, items=[{"menu_item_id": "ghost-dish", "quantity": 1}]),
        headers={
            **auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
            "Idempotency-Key": "idem-unknown",
        },
    )
    assert unknown_res.status_code == 400
    assert unknown_res.json()["error"]["code"] == "INVALID_MENU_ITEM"


@pytest.mark.asyncio
async def test_non_customer_cannot_create_order(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    res = await client.post(
        "/api/orders",
        json=_order_payload(str(seeded_actors["restaurant"].id)),
        headers={
            **auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
            "Idempotency-Key": "rider-order-attempt",
        },
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_unauthorized_order_access(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    create_res = await client.post(
        "/api/orders",
        json=_order_payload(str(seeded_actors["restaurant"].id)),
        headers={
            **auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
            "Idempotency-Key": "order-access-test",
        },
    )
    assert create_res.status_code == 201
    order_id = create_res.json()["id"]

    # Owning customer can view
    owner_cust = await client.get(
        f"/api/orders/{order_id}",
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert owner_cust.status_code == 200

    # Owning restaurant can view
    owner_rest = await client.get(
        f"/api/orders/{order_id}",
        headers=auth_headers(seeded_actors["owner_user"].id, UserRole.RESTAURANT),
    )
    assert owner_rest.status_code == 200

    # Admin can view
    admin_res = await client.get(
        f"/api/orders/{order_id}",
        headers=auth_headers(seeded_actors["admin_user"].id, UserRole.ADMIN),
    )
    assert admin_res.status_code == 200

    # Another customer CANNOT view
    other_cust = await client.get(
        f"/api/orders/{order_id}",
        headers=auth_headers(seeded_actors["other_customer_user"].id, UserRole.CUSTOMER),
    )
    assert other_cust.status_code == 403
    assert other_cust.json()["error"]["code"] == "FORBIDDEN"

    # Another restaurant owner CANNOT view
    other_rest = await client.get(
        f"/api/orders/{order_id}",
        headers=auth_headers(seeded_actors["other_owner_user"].id, UserRole.RESTAURANT),
    )
    assert other_rest.status_code == 403

    # Unassigned rider CANNOT view
    unassigned_rider = await client.get(
        f"/api/orders/{order_id}",
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert unassigned_rider.status_code == 403

    # Unauthenticated CANNOT view
    unauth = await client.get(f"/api/orders/{order_id}")
    assert unauth.status_code == 401
