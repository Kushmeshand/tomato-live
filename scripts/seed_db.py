"""Seed script to populate sample Tomato Live users and a restaurant.

Run with:
    python -m scripts.seed_db
"""

from __future__ import annotations

import asyncio

from app.core.security import hash_password
from app.db.session import AsyncSessionLocal
from app.models.customer import Customer
from app.models.enums import UserRole
from app.models.mixins import utc_now
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User
from sqlalchemy import select


async def seed() -> None:
    async with AsyncSessionLocal() as session:
        existing = await session.execute(select(User).where(User.email == "admin@tomatolive.dev"))
        if existing.scalar_one_or_none() is not None:
            print("Database already seeded. Skipping.")
            return

        admin = User(
            email="admin@tomatolive.dev",
            full_name="Tomato Admin",
            password_hash=hash_password("AdminPass123!"),
            role=UserRole.ADMIN,
        )
        customer_user = User(
            email="aarav@tomatolive.dev",
            full_name="Aarav Sharma",
            password_hash=hash_password("CustomerPass123!"),
            role=UserRole.CUSTOMER,
        )
        owner_user = User(
            email="spice@tomatolive.dev",
            full_name="Spice Route Kitchen",
            password_hash=hash_password("OwnerPass123!"),
            role=UserRole.RESTAURANT,
        )
        rider_user = User(
            email="vikram@tomatolive.dev",
            full_name="Vikram Rider",
            password_hash=hash_password("RiderPass123!"),
            role=UserRole.RIDER,
        )
        session.add_all([admin, customer_user, owner_user, rider_user])
        await session.flush()

        session.add(
            Customer(
                user_id=customer_user.id,
                phone="+919876543210",
                default_address="Indiranagar 100 Feet Road, Bengaluru",
                default_latitude=12.9716,
                default_longitude=77.5946,
            )
        )
        session.add(
            Rider(
                user_id=rider_user.id,
                capacity=2,
                active_order_count=0,
                is_online=True,
                last_seen=utc_now(),
                current_latitude=12.9750,
                current_longitude=77.6050,
                vehicle_number="KA-01-EQ-4242",
            )
        )
        session.add(
            Restaurant(
                owner_id=owner_user.id,
                name="Spice Route Kitchen",
                slug="spice-route-kitchen",
                address="Koramangala 4th Block, Bengaluru",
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
                        "price": "75.00",
                        "is_available": True,
                        "category": "Breads",
                    },
                    {
                        "id": "paneer-tikka",
                        "name": "Paneer Tikka",
                        "price": "260.00",
                        "is_available": True,
                        "category": "Starters",
                    },
                    {
                        "id": "mango-lassi",
                        "name": "Mango Lassi",
                        "price": "120.00",
                        "is_available": False,
                        "category": "Beverages",
                    },
                ],
            )
        )
        await session.commit()
        print("Seeded demo users (admin, customer, restaurant owner, rider) and Spice Route Kitchen.")


if __name__ == "__main__":
    asyncio.run(seed())
