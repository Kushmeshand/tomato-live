from __future__ import annotations

from datetime import timedelta
from typing import Any

import jwt
import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.core.security import create_access_token
from app.models.enums import UserRole
from tests.conftest import auth_headers


@pytest.mark.asyncio
async def test_register_customer_and_fetch_profile(client: AsyncClient) -> None:
    res = await client.post(
        "/api/auth/register",
        json={
            "email": "newuser@example.com",
            "full_name": "New Customer",
            "password": "StrongPassword123!",
            "role": "customer",
            "phone": "+919876543210",
        },
    )
    assert res.status_code == 201
    data = res.json()
    assert data["token_type"] == "bearer"
    assert data["user"]["email"] == "newuser@example.com"
    assert data["user"]["role"] == "customer"
    assert data["user"]["customer_id"] is not None

    me_res = await client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me_res.status_code == 200
    assert me_res.json()["id"] == data["user"]["id"]


@pytest.mark.asyncio
async def test_register_duplicate_email_returns_standard_error(client: AsyncClient) -> None:
    payload = {
        "email": "dup@example.com",
        "full_name": "Dup User",
        "password": "StrongPassword123!",
        "role": "customer",
    }
    first = await client.post("/api/auth/register", json=payload)
    assert first.status_code == 201

    second = await client.post("/api/auth/register", json=payload)
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "EMAIL_ALREADY_EXISTS"
    assert "message" in second.json()["error"]


@pytest.mark.asyncio
async def test_register_admin_is_forbidden(client: AsyncClient) -> None:
    res = await client.post(
        "/api/auth/register",
        json={
            "email": "hacker@example.com",
            "full_name": "Sneaky Admin",
            "password": "StrongPassword123!",
            "role": "admin",
        },
    )
    assert res.status_code == 403
    assert res.json()["error"]["code"] == "ADMIN_REGISTRATION_FORBIDDEN"


@pytest.mark.asyncio
async def test_login_success_and_wrong_password(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    ok_res = await client.post(
        "/api/auth/login",
        json={"email": "customer1@example.com", "password": "Secret123!"},
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["access_token"]

    bad_res = await client.post(
        "/api/auth/login",
        json={"email": "customer1@example.com", "password": "WrongPassword!"},
    )
    assert bad_res.status_code == 401
    assert bad_res.json()["error"]["code"] == "INVALID_CREDENTIALS"


@pytest.mark.asyncio
async def test_jwt_verification_missing_invalid_and_expired(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    # Missing token
    missing = await client.get("/api/auth/me")
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "MISSING_TOKEN"

    # Malformed token
    invalid = await client.get("/api/auth/me", headers={"Authorization": "Bearer not-a-jwt"})
    assert invalid.status_code == 401
    assert invalid.json()["error"]["code"] == "INVALID_TOKEN"

    # Expired token
    user = seeded_actors["customer_user"]
    expired_token, _ = create_access_token(
        subject=user.id,
        role=user.role.value,
        expires_delta=timedelta(seconds=-10),
    )
    expired = await client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired.status_code == 401
    assert expired.json()["error"]["code"] == "TOKEN_EXPIRED"

    # Forged signature token
    forged = jwt.encode(
        {"sub": str(user.id), "role": "admin", "exp": 9999999999, "iat": 1, "type": "access"},
        "wrong-secret-key-at-least-32-bytes-long",
        algorithm=settings.JWT_ALGORITHM,
    )
    forged_res = await client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {forged}"},
    )
    assert forged_res.status_code == 401
    assert forged_res.json()["error"]["code"] == "INVALID_TOKEN"


@pytest.mark.asyncio
async def test_role_permissions_enforced_on_restaurant_creation(
    client: AsyncClient, seeded_actors: dict[str, Any]
) -> None:
    payload = {
        "name": "Unauthorized Kitchen",
        "address": "MG Road, Bengaluru",
        "latitude": 12.9756,
        "longitude": 77.6066,
        "menu": [{"id": "item-1", "name": "Biryani", "price": "250.00"}],
    }

    # Customer cannot create a restaurant
    cust_res = await client.post(
        "/api/restaurants",
        json=payload,
        headers=auth_headers(seeded_actors["customer_user"].id, UserRole.CUSTOMER),
    )
    assert cust_res.status_code == 403
    assert cust_res.json()["error"]["code"] == "FORBIDDEN"

    # Rider cannot create a restaurant
    rider_res = await client.post(
        "/api/restaurants",
        json=payload,
        headers=auth_headers(seeded_actors["rider_user"].id, UserRole.RIDER),
    )
    assert rider_res.status_code == 403

    # Restaurant owner can create a restaurant
    owner_res = await client.post(
        "/api/restaurants",
        json=payload,
        headers=auth_headers(seeded_actors["owner_user"].id, UserRole.RESTAURANT),
    )
    assert owner_res.status_code == 201
    assert owner_res.json()["name"] == "Unauthorized Kitchen"
