from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.customer import Customer


class CustomerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_user_id(self, user_id: UUID) -> Customer | None:
        stmt = select(Customer).where(Customer.user_id == user_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        user_id: UUID,
        phone: str | None = None,
        default_address: str | None = None,
        default_latitude: float | None = None,
        default_longitude: float | None = None,
    ) -> Customer:
        customer = Customer(
            user_id=user_id,
            phone=phone,
            default_address=default_address,
            default_latitude=default_latitude,
            default_longitude=default_longitude,
        )
        self.session.add(customer)
        await self.session.flush()
        return customer
