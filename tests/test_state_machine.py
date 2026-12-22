from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OrderStatus, UserRole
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
async def test_cannot_accept_or_place_unpaid_order(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    order_id = await _create_order(client, seeded_actors, "unpaid-guard-1")

    # Restaurant cannot accept a PENDING_PAYMENT order
    accept_res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=auth_headers(seeded_actors["owner_user"].id, UserRole.RESTAURANT),
    )
    assert accept_res.status_code == 409
    assert accept_res.json()["error"]["code"] == "PAYMENT_REQUIRED"

    # Even admin cannot manually push PENDING_PAYMENT -> PLACED via public status endpoint
    place_res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "PLACED"},
        headers=auth_headers(seeded_actors["admin_user"].id, UserRole.ADMIN),
    )
    assert place_res.status_code == 409
    assert place_res.json()["error"]["code"] == "PAYMENT_REQUIRED"


@pytest.mark.asyncio
async def test_full_legal_order_lifecycle(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_order(client, seeded_actors, "lifecycle-happy-1")
    await mark_order_paid_and_placed(
        db_session,
        UUID(order_id),
        rider_id=seeded_actors["rider"].id,
        status=OrderStatus.PLACED,
    )

    # PLACED -> ACCEPTED (restaurant owner)
    r1 = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=auth_headers(seeded_actors["owner_user"].id, UserRole.RESTAURANT),
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "ACCEPTED"
    assert r1.json()["accepted_at"] is not None

    # ACCEPTED -> READY (restaurant owner)
    r2 = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "READY"},
        headers=auth_headers(seeded_actors["owner_user"].id, UserRole.RESTAURANT),
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "READY"
    assert r2.json()["ready_at"] is not None

    # READY -> PICKED_UP (assigned rider)
    r3 = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "PICKED_UP"},
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert r3.status_code == 200
    assert r3.json()["status"] == "PICKED_UP"
    assert r3.json()["picked_up_at"] is not None
    assert r3.json()["rider"]["id"] == str(seeded_actors["rider"].id)

    # PICKED_UP -> DELIVERED (assigned rider)
    r4 = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "DELIVERED"},
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert r4.status_code == 200
    assert r4.json()["status"] == "DELIVERED"
    assert r4.json()["delivered_at"] is not None

    # DELIVERED is terminal -> cannot cancel
    r5 = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "CANCELLED"},
        headers=auth_headers(seeded_actors["admin_user"].id, UserRole.ADMIN),
    )
    assert r5.status_code == 409
    assert r5.json()["error"]["code"] == "INVALID_STATE_TRANSITION"


@pytest.mark.asyncio
async def test_illegal_transitions_and_role_guards(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_order(client, seeded_actors, "illegal-trans-1")
    await mark_order_paid_and_placed(
        db_session,
        UUID(order_id),
        rider_id=seeded_actors["rider"].id,
        status=OrderStatus.PLACED,
    )

    # Skipping states: PLACED -> DELIVERED
    skip_res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "DELIVERED"},
        headers=auth_headers(seeded_actors["admin_user"].id, UserRole.ADMIN),
    )
    assert skip_res.status_code == 409
    assert skip_res.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

    # Customer cannot accept an order
    cust_accept = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert cust_accept.status_code == 403

    # Unrelated restaurant owner cannot accept another restaurant's order
    other_owner_accept = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=auth_headers(seeded_actors["other_owner_user"].id, UserRole.RESTAURANT),
    )
    assert other_owner_accept.status_code == 403

    # Move to READY, then confirm unassigned rider cannot pick up
    await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "ACCEPTED"},
        headers=auth_headers(seeded_actors["owner_user"].id, UserRole.RESTAURANT),
    )
    await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "READY"},
        headers=auth_headers(seeded_actors["owner_user"].id, UserRole.RESTAURANT),
    )
    wrong_rider = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "PICKED_UP"},
        headers=auth_headers(seeded_actors["other_rider_user"].id, UserRole.RIDER),
    )
    assert wrong_rider.status_code == 403

    # Restaurant cannot jump READY -> PICKED_UP
    rest_pickup = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "PICKED_UP"},
        headers=auth_headers(seeded_actors["owner_user"].id, UserRole.RESTAURANT),
    )
    assert rest_pickup.status_code == 403


@pytest.mark.asyncio
async def test_cancellation_rules(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    # Customer can cancel own PENDING_PAYMENT order
    order_id = await _create_order(client, seeded_actors, "cancel-pending-1")
    res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "CANCELLED", "reason": "Changed my mind"},
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert res.status_code == 200
    assert res.json()["status"] == "CANCELLED"
    assert res.json()["cancellation_reason"] == "Changed my mind"
    assert res.json()["cancelled_at"] is not None

    # Customer cannot cancel once ACCEPTED
    order_id_2 = await _create_order(client, seeded_actors, "cancel-accepted-2")
    await mark_order_paid_and_placed(
        db_session,
        UUID(order_id_2),
        status=OrderStatus.ACCEPTED,
    )
    deny_res = await client.post(
        f"/api/orders/{order_id_2}/status",
        json={"status": "CANCELLED"},
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert deny_res.status_code == 403
