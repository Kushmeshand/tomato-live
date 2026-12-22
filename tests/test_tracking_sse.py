from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OrderStatus, UserRole
from app.services.tracking_events import (
    get_events_since,
    publish_tracking_event,
    tracking_channel,
)
from tests.conftest import auth_headers, mark_order_paid_and_placed
from tests.fake_redis import FakeRedis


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
async def test_sse_rejects_unauthorized_customer_and_unassigned_rider(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_order(client, seeded_actors, "sse-auth-1")

    unauth = await client.get(f"/api/orders/{order_id}/track")
    assert unauth.status_code == 401

    other_cust = await client.get(
        f"/api/orders/{order_id}/track",
        headers=auth_headers(seeded_actors["other_customer_user"].id, UserRole.CUSTOMER),
    )
    assert other_cust.status_code == 403

    unassigned_rider = await client.get(
        f"/api/orders/{order_id}/track",
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert unassigned_rider.status_code == 403


@pytest.mark.asyncio
async def test_sse_connected_snapshot_and_last_event_id_replay(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_order(client, seeded_actors, "sse-stream-1")
    await mark_order_paid_and_placed(
        db_session,
        UUID(order_id),
        rider_id=seeded_actors["rider"].id,
        status=OrderStatus.PICKED_UP,
    )

    # Publish two events to the order channel buffer before client reconnects
    e1 = await publish_tracking_event(
        redis=fake_redis,
        order_id=order_id,
        event="location_update",
        data={"order_id": order_id, "lat": 12.94, "lng": 77.62},
        event_id="evt-1",
    )
    e2 = await publish_tracking_event(
        redis=fake_redis,
        order_id=order_id,
        event="status_update",
        data={"order_id": order_id, "status": "PICKED_UP"},
        event_id="evt-2",
    )
    assert e1 == "evt-1" and e2 == "evt-2"

    missed = await get_events_since(redis=fake_redis, order_id=order_id, last_event_id="evt-1")
    assert len(missed) == 1
    assert missed[0]["id"] == "evt-2"
    assert missed[0]["event"] == "status_update"

    # Verify authorized customer receives SSE connected + replayed event cleanly
    # and disconnects gracefully (mock immediate disconnect after initial replay).
    from unittest.mock import patch

    with patch("starlette.requests.Request.is_disconnected", return_value=True):
        resp = await client.get(
            f"/api/orders/{order_id}/track",
            headers={
                **auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
                "Last-Event-ID": "evt-1",
            },
        )
    assert resp.status_code == 200
    assert "text/event-stream" in resp.headers.get("content-type", "")
    assert "event: connected" in resp.text
    assert "event: status_update" in resp.text
    assert "id: evt-2" in resp.text


@pytest.mark.asyncio
async def test_location_and_status_publish_to_redis_pubsub(
    client: AsyncClient,
    db_session: AsyncSession,
    fake_redis: FakeRedis,
    seeded_actors: dict[str, Any],
) -> None:
    order_id = await _create_order(client, seeded_actors, "sse-pubsub-1")
    rider = seeded_actors["rider"]
    await mark_order_paid_and_placed(
        db_session,
        UUID(order_id),
        rider_id=rider.id,
        status=OrderStatus.PICKED_UP,
    )

    pubsub = fake_redis.pubsub()
    await pubsub.subscribe(tracking_channel(order_id))

    # 1. Rider GPS update -> publishes location_update + eta_update
    loc_res = await client.post(
        f"/api/riders/{rider.id}/location",
        json={"lat": 12.9550, "lng": 77.6150},
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert loc_res.status_code == 200

    msg1 = await pubsub.get_message(timeout=0.5)
    msg2 = await pubsub.get_message(timeout=0.5)
    assert msg1 is not None and msg2 is not None
    ev1 = json.loads(msg1["data"])
    ev2 = json.loads(msg2["data"])
    assert {ev1["event"], ev2["event"]} == {"location_update", "eta_update"}
    loc_ev = ev1 if ev1["event"] == "location_update" else ev2
    assert abs(loc_ev["data"]["lat"] - 12.9550) < 1e-6
    assert loc_ev["data"]["eta_minutes"] is not None

    # 2. Rider completes delivery -> publishes status_update (DELIVERED) + eta_update (0)
    deliv_res = await client.post(
        f"/api/orders/{order_id}/status",
        json={"status": "DELIVERED"},
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert deliv_res.status_code == 200

    msg3 = await pubsub.get_message(timeout=0.5)
    msg4 = await pubsub.get_message(timeout=0.5)
    assert msg3 is not None and msg4 is not None
    ev3 = json.loads(msg3["data"])
    assert ev3["event"] == "status_update"
    assert ev3["data"]["status"] == "DELIVERED"

    await pubsub.aclose()
