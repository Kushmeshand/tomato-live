from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401
from app.core.config import settings
from app.core.redis import get_redis
from app.core.security import create_access_token, hash_password
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app
from tests.fake_redis import FakeRedis
from app.models.customer import Customer
from app.models.enums import OrderStatus, PaymentStatus, UserRole
from app.models.mixins import utc_now
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User


@pytest_asyncio.fixture
async def test_engine() -> AsyncGenerator[AsyncEngine, None]:
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_fk(dbapi_conn: Any, _record: Any) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    try:
        yield engine
    finally:
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(test_engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    session_factory = async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture
async def fake_redis() -> FakeRedis:
    return FakeRedis()


@pytest_asyncio.fixture
async def client(test_engine: AsyncEngine, fake_redis: FakeRedis) -> AsyncGenerator[AsyncClient, None]:
    # Ensure Redis stays disabled for lifespan/health pings inside tests regardless of local .env,
    # while injecting our in-memory FakeRedis into routes that use get_redis().
    settings.REDIS_ENABLED = False

    session_factory = async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
    app = create_app()

    async def _override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise

    async def _override_get_redis() -> FakeRedis:
        return fake_redis

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_redis] = _override_get_redis

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


def auth_headers(user_id: UUID, role: UserRole) -> dict[str, str]:
    token, _ = create_access_token(subject=user_id, role=role.value)
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def seeded_actors(db_session: AsyncSession) -> dict[str, Any]:
    """Create isolated customer, restaurant owner, second customer, riders, and admin."""
    customer_user = User(
        email="customer1@example.com",
        full_name="Aarav Customer",
        password_hash=hash_password("Secret123!"),
        role=UserRole.CUSTOMER,
    )
    other_customer_user = User(
        email="customer2@example.com",
        full_name="Priya Customer",
        password_hash=hash_password("Secret123!"),
        role=UserRole.CUSTOMER,
    )
    owner_user = User(
        email="owner1@example.com",
        full_name="Spice Owner",
        password_hash=hash_password("Secret123!"),
        role=UserRole.RESTAURANT,
    )
    other_owner_user = User(
        email="owner2@example.com",
        full_name="Other Owner",
        password_hash=hash_password("Secret123!"),
        role=UserRole.RESTAURANT,
    )
    rider_user = User(
        email="rider1@example.com",
        full_name="Vikram Rider",
        password_hash=hash_password("Secret123!"),
        role=UserRole.RIDER,
    )
    other_rider_user = User(
        email="rider2@example.com",
        full_name="Rohan Rider",
        password_hash=hash_password("Secret123!"),
        role=UserRole.RIDER,
    )
    admin_user = User(
        email="admin@example.com",
        full_name="Platform Admin",
        password_hash=hash_password("AdminPass123!"),
        role=UserRole.ADMIN,
    )
    db_session.add_all(
        [
            customer_user,
            other_customer_user,
            owner_user,
            other_owner_user,
            rider_user,
            other_rider_user,
            admin_user,
        ]
    )
    await db_session.flush()

    customer = Customer(user_id=customer_user.id, phone="+919999000001")
    other_customer = Customer(user_id=other_customer_user.id, phone="+919999000002")
    rider = Rider(
        user_id=rider_user.id,
        capacity=2,
        active_order_count=0,
        is_online=True,
        last_seen=utc_now(),
        current_latitude=12.9716,
        current_longitude=77.5946,
        vehicle_number="KA-01-AA-1111",
    )
    other_rider = Rider(
        user_id=other_rider_user.id,
        capacity=2,
        active_order_count=0,
        is_online=True,
        last_seen=utc_now(),
        vehicle_number="KA-01-BB-2222",
    )
    restaurant = Restaurant(
        owner_id=owner_user.id,
        name="Spice Route",
        slug="spice-route",
        address="Koramangala, Bengaluru",
        latitude=12.9352,
        longitude=77.6245,
        is_active=True,
        menu=[
            {
                "id": "butter-chicken",
                "name": "Butter Chicken",
                "price": "320.00",
                "is_available": True,
                "category": "Mains",
            },
            {
                "id": "garlic-naan",
                "name": "Garlic Naan",
                "price": "75.50",
                "is_available": True,
                "category": "Breads",
            },
            {
                "id": "sold-out-lassi",
                "name": "Mango Lassi",
                "price": "120.00",
                "is_available": False,
                "category": "Beverages",
            },
        ],
    )
    other_restaurant = Restaurant(
        owner_id=other_owner_user.id,
        name="Dosa Plaza",
        slug="dosa-plaza",
        address="Indiranagar, Bengaluru",
        latitude=12.9784,
        longitude=77.6408,
        is_active=True,
        menu=[
            {
                "id": "masala-dosa",
                "name": "Masala Dosa",
                "price": "150.00",
                "is_available": True,
                "category": "South Indian",
            }
        ],
    )
    db_session.add_all([customer, other_customer, rider, other_rider, restaurant, other_restaurant])
    await db_session.commit()

    return {
        "customer_user": customer_user,
        "customer": customer,
        "other_customer_user": other_customer_user,
        "other_customer": other_customer,
        "owner_user": owner_user,
        "other_owner_user": other_owner_user,
        "rider_user": rider_user,
        "rider": rider,
        "other_rider_user": other_rider_user,
        "other_rider": other_rider,
        "admin_user": admin_user,
        "restaurant": restaurant,
        "other_restaurant": other_restaurant,
    }


async def mark_order_paid_and_placed(
    db_session: AsyncSession,
    order_id: UUID,
    *,
    rider_id: UUID | None = None,
    status: OrderStatus = OrderStatus.PLACED,
) -> Order:
    """Test helper simulating Prompt 2's verified payment webhook transition."""
    order = await db_session.get(Order, order_id)
    assert order is not None
    order.payment_status = PaymentStatus.CAPTURED
    order.status = status
    order.placed_at = utc_now()
    if rider_id is not None:
        order.rider_id = rider_id
    await db_session.commit()
    return order
