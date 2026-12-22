from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.restaurant import Restaurant


class RestaurantRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, restaurant_id: UUID) -> Restaurant | None:
        stmt = select(Restaurant).where(Restaurant.id == restaurant_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_slug(self, slug: str) -> Restaurant | None:
        stmt = select(Restaurant).where(Restaurant.slug == slug)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_active(self, *, limit: int = 50, offset: int = 0) -> list[Restaurant]:
        stmt = (
            select(Restaurant)
            .where(Restaurant.is_active.is_(True))
            .order_by(Restaurant.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create(
        self,
        *,
        owner_id: UUID,
        name: str,
        slug: str,
        address: str,
        latitude: float,
        longitude: float,
        menu: list[dict[str, Any]],
    ) -> Restaurant:
        restaurant = Restaurant(
            owner_id=owner_id,
            name=name.strip(),
            slug=slug,
            address=address.strip(),
            latitude=latitude,
            longitude=longitude,
            is_active=True,
            menu=menu,
        )
        self.session.add(restaurant)
        await self.session.flush()
        return restaurant
