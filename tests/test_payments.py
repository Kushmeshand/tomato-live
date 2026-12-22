from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.webhook_security import build_signature_header
from app.models.enums import OrderStatus, PaymentStatus, UserRole
from app.models.order import Order
from tests.conftest import auth_headers


async def _create_order(client: AsyncClient, actors: dict[str, Any], key: str) -> dict[str, Any]:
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
    return res.json()


def _signed_request(payload: dict[str, Any], *, ts: int | None = None, secret: str | None = None) -> tuple[bytes, dict[str, str]]:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    timestamp = ts if ts is not None else int(time.time())
    sig = build_signature_header(
        secret=secret or settings.PAYMENT_WEBHOOK_SECRET,
        timestamp=timestamp,
        raw_body=raw,
    )
    return raw, {"Content-Type": "application/json", "X-Signature": sig}


@pytest.mark.asyncio
async def test_valid_payment_webhook_places_order(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    order = await _create_order(client, seeded_actors, "pay-valid-1")
    assert order["status"] == "PENDING_PAYMENT"

    raw, headers = _signed_request(
        {
            "id": "evt_valid_001",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": float(order["total"])},
        }
    )
    res = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "processed"
    assert body["order_status"] == "PLACED"
    assert body["payment_status"] == "CAPTURED"

    refreshed = await db_session.get(Order, UUID(order["id"]))
    assert refreshed is not None
    assert refreshed.status == OrderStatus.PLACED
    assert refreshed.payment_status == PaymentStatus.CAPTURED
    assert refreshed.placed_at is not None


@pytest.mark.asyncio
async def test_invalid_hmac_and_missing_signature_return_401(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    order = await _create_order(client, seeded_actors, "pay-badsig-1")
    payload = {
        "id": "evt_badsig_001",
        "type": "payment.succeeded",
        "data": {"order_id": order["id"], "amount": 320.0},
    }

    # Wrong secret
    raw, bad_headers = _signed_request(payload, secret="whsec_wrong_secret_key")
    res = await client.post("/api/payments/webhook", content=raw, headers=bad_headers)
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "INVALID_SIGNATURE"

    # Tampered raw body after signing
    tampered = json.dumps(
        {
            "id": "evt_badsig_001",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": 1.0},
        },
        separators=(",", ":"),
    ).encode("utf-8")
    _, orig_headers = _signed_request(payload)
    tampered_res = await client.post("/api/payments/webhook", content=tampered, headers=orig_headers)
    assert tampered_res.status_code == 401

    # Missing header
    missing_res = await client.post("/api/payments/webhook", content=raw)
    assert missing_res.status_code == 401
    assert missing_res.json()["error"]["code"] == "MISSING_SIGNATURE"


@pytest.mark.asyncio
async def test_stale_timestamp_rejected_with_401(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    order = await _create_order(client, seeded_actors, "pay-stale-1")
    old_ts = int(time.time()) - (settings.PAYMENT_WEBHOOK_TOLERANCE_SECONDS + 120)
    raw, headers = _signed_request(
        {
            "id": "evt_stale_001",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": 320.0},
        },
        ts=old_ts,
    )
    res = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "STALE_WEBHOOK_TIMESTAMP"


@pytest.mark.asyncio
async def test_malformed_webhook_payload_rejected(client: AsyncClient) -> None:
    raw = b"{not-valid-json"
    ts = int(time.time())
    sig = build_signature_header(
        secret=settings.PAYMENT_WEBHOOK_SECRET,
        timestamp=ts,
        raw_body=raw,
    )
    res = await client.post(
        "/api/payments/webhook",
        content=raw,
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "MALFORMED_WEBHOOK_PAYLOAD"


@pytest.mark.asyncio
async def test_duplicate_webhook_event_processed_once(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    order = await _create_order(client, seeded_actors, "pay-dup-1")
    raw, headers = _signed_request(
        {
            "id": "evt_dup_001",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": 320.0},
        }
    )
    first = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert first.status_code == 200
    assert first.json()["status"] == "processed"

    second = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"


@pytest.mark.asyncio
async def test_wrong_amount_rejected_without_placing_order(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    order = await _create_order(client, seeded_actors, "pay-amount-1")
    raw, headers = _signed_request(
        {
            "id": "evt_wrong_amt_001",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": 100.0},
        }
    )
    res = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "PAYMENT_AMOUNT_MISMATCH"

    refreshed = await db_session.get(Order, UUID(order["id"]))
    assert refreshed is not None
    assert refreshed.status == OrderStatus.PENDING_PAYMENT


@pytest.mark.asyncio
async def test_payment_failure_does_not_place_or_accept_order(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    order = await _create_order(client, seeded_actors, "pay-fail-1")
    raw, headers = _signed_request(
        {
            "id": "evt_fail_001",
            "type": "payment.failed",
            "data": {
                "order_id": order["id"],
                "amount": 320.0,
                "failure_reason": "Insufficient funds",
            },
        }
    )
    res = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert res.status_code == 200
    assert res.json()["order_status"] == "PENDING_PAYMENT"
    assert res.json()["payment_status"] == "FAILED"

    # Restaurant must still be blocked from accepting
    accept_res = await client.post(
        f"/api/orders/{order['id']}/status",
        json={"status": "ACCEPTED"},
        headers=auth_headers(seeded_actors["owner_user"].id, UserRole.RESTAURANT),
    )
    assert accept_res.status_code == 409
    assert accept_res.json()["error"]["code"] == "PAYMENT_REQUIRED"


@pytest.mark.asyncio
async def test_cancelled_order_ignores_late_payment_success(
    client: AsyncClient,
    db_session: AsyncSession,
    seeded_actors: dict[str, Any],
) -> None:
    order = await _create_order(client, seeded_actors, "pay-cancel-late-1")

    cancel_res = await client.post(
        f"/api/orders/{order['id']}/status",
        json={"status": "CANCELLED", "reason": "Customer cancelled"},
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert cancel_res.status_code == 200

    raw, headers = _signed_request(
        {
            "id": "evt_late_after_cancel_001",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": 320.0},
        }
    )
    res = await client.post("/api/payments/webhook", content=raw, headers=headers)
    assert res.status_code == 200
    assert res.json()["status"] == "ignored"
    assert res.json()["order_status"] == "CANCELLED"

    refreshed = await db_session.get(Order, UUID(order["id"]))
    assert refreshed is not None
    assert refreshed.status == OrderStatus.CANCELLED


@pytest.mark.asyncio
async def test_concurrent_duplicate_webhooks_safe(tmp_path: Any) -> None:
    """Five simultaneous duplicate webhooks across independent DB connections -> 1 processed, 4 duplicate."""
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.core.security import hash_password
    from app.db.base import Base
    from app.models.customer import Customer
    from app.models.restaurant import Restaurant
    from app.models.user import User
    from app.services.payment_service import PaymentService

    db_file = tmp_path / "conc_webhook.db"
    eng = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )

    @event.listens_for(eng.sync_engine, "connect")
    def _cfg(conn: Any, _rec: Any) -> None:
        cur = conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=10000")
        cur.close()

    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False)
    async with factory() as seed:
        c_user = User(email="cw@t.com", full_name="Cust", password_hash=hash_password("Pass1234!"), role=UserRole.CUSTOMER)
        o_user = User(email="ow@t.com", full_name="Own", password_hash=hash_password("Pass1234!"), role=UserRole.RESTAURANT)
        seed.add_all([c_user, o_user])
        await seed.flush()
        cust = Customer(user_id=c_user.id)
        rest = Restaurant(owner_id=o_user.id, name="RW", slug="rw-1", address="Addr", latitude=12.93, longitude=77.62, menu=[])
        seed.add_all([cust, rest])
        await seed.flush()
        order = Order(
            customer_id=cust.id,
            restaurant_id=rest.id,
            status=OrderStatus.PENDING_PAYMENT,
            payment_status=PaymentStatus.PENDING,
            total=320,
            delivery_address="Indiranagar",
            delivery_latitude=12.97,
            delivery_longitude=77.59,
        )
        seed.add(order)
        await seed.commit()
        order_id = str(order.id)

    raw, headers = _signed_request(
        {
            "id": "evt_concurrent_001",
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": 320.0},
        }
    )

    async def _send_one() -> str:
        async with factory() as sess:
            res = await PaymentService(sess).process_webhook(
                raw_body=raw,
                signature_header=headers["X-Signature"],
            )
            return res.status

    statuses = await asyncio.gather(*[_send_one() for _ in range(5)])
    assert statuses.count("processed") == 1
    assert statuses.count("duplicate") == 4
    await eng.dispose()


@pytest.mark.asyncio
async def test_initiate_payment_helper_and_ownership(
    client: AsyncClient,
    seeded_actors: dict[str, Any],
) -> None:
    order = await _create_order(client, seeded_actors, "pay-init-1")

    ok = await client.post(
        "/api/payments/initiate",
        json={"order_id": order["id"]},
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "PENDING"
    assert ok.json()["amount"] == "320.00"

    denied = await client.post(
        "/api/payments/initiate",
        json={"order_id": order["id"]},
        headers=auth_headers(seeded_actors["other_customer_user"].id, UserRole.CUSTOMER),
    )
    assert denied.status_code == 403
