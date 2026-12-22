from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.rider import Rider


class RiderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_user_id(self, user_id: UUID) -> Rider | None:
        stmt = select(Rider).where(Rider.user_id == user_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_id(self, rider_id: UUID) -> Rider | None:
        stmt = select(Rider).where(Rider.id == rider_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        user_id: UUID,
        capacity: int = 2,
        vehicle_number: str | None = None,
    ) -> Rider:
        rider = Rider(
            user_id=user_id,
            capacity=capacity,
            active_order_count=0,
            is_online=False,
            vehicle_number=vehicle_number,
        )
        self.session.add(rider)
        await self.session.flush()
        return rider
