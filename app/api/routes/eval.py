from __future__ import annotations

import logging
import random
from uuid import uuid4

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.errors import NotFoundError, ValidationAppError
from app.core.redis import get_redis
from app.core.security import create_access_token, hash_password
from app.db.session import get_db
from app.models.customer import Customer
from app.models.enums import UserRole
from app.models.mixins import utc_now
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User
from app.schemas.eval import (
    EvalActorsRequest,
    EvalActorsResponse,
    EvalRiderActor,
    EvalSimpleActor,
)
from app.services.location_service import RIDERS_GEO_KEY, RIDERS_LAST_SEEN_KEY

logger = logging.getLogger("tomato_live.eval")

router = APIRouter(prefix="/eval", tags=["Evaluation (Flag-Gated)"])


@router.post(
    "/actors",
    response_model=EvalActorsResponse,
    summary="Create real DB-backed riders, restaurants, and customers for evaluation",
)
async def create_eval_actors(
    payload: EvalActorsRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> EvalActorsResponse:
    # Strictly disabled (HTTP 404) unless ENABLE_EVAL_ENDPOINTS=true.
    if not settings.ENABLE_EVAL_ENDPOINTS:
        raise NotFoundError(code="NOT_FOUND", message="Resource not found.")

    if payload.riders > settings.EVAL_MAX_RIDERS:
        raise ValidationAppError(
            code="EVAL_LIMIT_EXCEEDED",
            message=f"Requested riders ({payload.riders}) exceeds limit ({settings.EVAL_MAX_RIDERS}).",
        )
    if payload.restaurants > settings.EVAL_MAX_RESTAURANTS:
        raise ValidationAppError(
            code="EVAL_LIMIT_EXCEEDED",
            message=(
                f"Requested restaurants ({payload.restaurants}) exceeds limit "
                f"({settings.EVAL_MAX_RESTAURANTS})."
            ),
        )
    if payload.customers > settings.EVAL_MAX_CUSTOMERS:
        raise ValidationAppError(
            code="EVAL_LIMIT_EXCEEDED",
            message=(
                f"Requested customers ({payload.customers}) exceeds limit "
                f"({settings.EVAL_MAX_CUSTOMERS})."
            ),
        )

    batch_id = uuid4().hex[:8]
    now = utc_now()
    now_ts = now.timestamp()
    rng = random.Random(batch_id)

    # Pre-hash one ephemeral random password once per batch for speed + security.
    shared_hash = hash_password(f"eval-{uuid4().hex}")

    users: list[User] = []
    riders: list[Rider] = []
    restaurants: list[Restaurant] = []
    customers: list[Customer] = []

    rider_actors: list[EvalRiderActor] = []
    restaurant_actors: list[EvalSimpleActor] = []
    customer_actors: list[EvalSimpleActor] = []
    geo_entries: list[tuple[float, float, str]] = []

    # 1. Riders (pre-assigned UUIDs for bulk insert — avoids N sequential flushes)
    for idx in range(payload.riders):
        lat = max(-90.0, min(90.0, payload.near.lat + rng.uniform(-0.015, 0.015)))
        lng = max(-180.0, min(180.0, payload.near.lng + rng.uniform(-0.015, 0.015)))
        user_id = uuid4()
        rider_id = uuid4()
        users.append(
            User(
                id=user_id,
                email=f"eval-rider-{batch_id}-{idx}@eval.tomatolive.local",
                full_name=f"Eval Rider {idx + 1}",
                password_hash=shared_hash,
                role=UserRole.RIDER,
                is_active=True,
            )
        )
        riders.append(
            Rider(
                id=rider_id,
                user_id=user_id,
                capacity=payload.rider_capacity,
                active_order_count=0,
                is_online=True,
                last_seen=now,
                current_latitude=lat,
                current_longitude=lng,
                vehicle_number=f"EV-{idx % 99:02d}-{batch_id[:4].upper()}",
            )
        )
        token, _ = create_access_token(subject=user_id, role=UserRole.RIDER.value)
        rider_actors.append(
            EvalRiderActor(id=rider_id, token=token, capacity=payload.rider_capacity)
        )
        geo_entries.append((lng, lat, str(rider_id)))

    # 2. Restaurants (pre-populated with standard valid menu items for immediate ordering)
    default_menu = [
        {"id": "butter-chicken", "name": "Butter Chicken", "price": "320.00", "is_available": True, "category": "Mains"},
        {"id": "paneer-tikka", "name": "Paneer Tikka", "price": "260.00", "is_available": True, "category": "Starters"},
        {"id": "garlic-naan", "name": "Garlic Naan", "price": "75.00", "is_available": True, "category": "Breads"},
        {"id": "item-1", "name": "Signature Combo", "price": "250.00", "is_available": True, "category": "Combos"},
    ]
    for idx in range(payload.restaurants):
        lat = max(-90.0, min(90.0, payload.near.lat + rng.uniform(-0.01, 0.01)))
        lng = max(-180.0, min(180.0, payload.near.lng + rng.uniform(-0.01, 0.01)))
        user_id = uuid4()
        rest_id = uuid4()
        users.append(
            User(
                id=user_id,
                email=f"eval-rest-{batch_id}-{idx}@eval.tomatolive.local",
                full_name=f"Eval Restaurant Owner {idx + 1}",
                password_hash=shared_hash,
                role=UserRole.RESTAURANT,
                is_active=True,
            )
        )
        restaurants.append(
            Restaurant(
                id=rest_id,
                owner_id=user_id,
                name=f"Eval Kitchen {batch_id}-{idx + 1}",
                slug=f"eval-kitchen-{batch_id}-{idx + 1}",
                address=f"Sector {idx + 1}, Eval Zone",
                latitude=lat,
                longitude=lng,
                is_active=True,
                menu=default_menu,
            )
        )
        token, _ = create_access_token(subject=user_id, role=UserRole.RESTAURANT.value)
        restaurant_actors.append(EvalSimpleActor(id=rest_id, token=token))

    # 3. Customers
    for idx in range(payload.customers):
        lat = max(-90.0, min(90.0, payload.near.lat + rng.uniform(-0.02, 0.02)))
        lng = max(-180.0, min(180.0, payload.near.lng + rng.uniform(-0.02, 0.02)))
        user_id = uuid4()
        cust_id = uuid4()
        users.append(
            User(
                id=user_id,
                email=f"eval-cust-{batch_id}-{idx}@eval.tomatolive.local",
                full_name=f"Eval Customer {idx + 1}",
                password_hash=shared_hash,
                role=UserRole.CUSTOMER,
                is_active=True,
            )
        )
        customers.append(
            Customer(
                id=cust_id,
                user_id=user_id,
                phone=f"+919000{idx:06d}",
                default_address=f"Eval Address {idx + 1}",
                default_latitude=lat,
                default_longitude=lng,
            )
        )
        token, _ = create_access_token(subject=user_id, role=UserRole.CUSTOMER.value)
        customer_actors.append(EvalSimpleActor(id=cust_id, token=token))

    # Bulk persist parent users first, then dependent actor rows (FK-safe).
    db.add_all(users)
    await db.flush()
    db.add_all(riders)
    db.add_all(restaurants)
    db.add_all(customers)
    await db.commit()

    # Seed Redis GEO + last_seen heartbeats so riders are immediately dispatchable.
    if redis is not None and geo_entries:
        try:
            pipe = redis.pipeline(transaction=False)
            for lng, lat, member in geo_entries:
                pipe.geoadd(RIDERS_GEO_KEY, (lng, lat, member))
                pipe.zadd(RIDERS_LAST_SEEN_KEY, {member: now_ts})
            await pipe.execute()
        except Exception as exc:  # pragma: no cover - network dependent
            logger.warning("Failed seeding eval riders into Redis GEO: %s", exc)

    logger.info(
        "Created evaluation actor batch",
        extra={
            "event": "eval_actors_created",
            "batch_id": batch_id,
            "riders": len(rider_actors),
            "restaurants": len(restaurant_actors),
            "customers": len(customer_actors),
        },
    )
    return EvalActorsResponse(
        riders=rider_actors,
        restaurants=restaurant_actors,
        customers=customer_actors,
    )
