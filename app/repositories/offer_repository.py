from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import OfferStatus
from app.models.rider_offer import RiderOffer


class OfferRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, offer_id: UUID, *, for_update: bool = False) -> RiderOffer | None:
        stmt = select(RiderOffer).where(RiderOffer.id == offer_id)
        if for_update:
            stmt = stmt.with_for_update()
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_active_pending_for_order(
        self, order_id: UUID, *, now: datetime
    ) -> RiderOffer | None:
        stmt = select(RiderOffer).where(
            RiderOffer.order_id == order_id,
            RiderOffer.status == OfferStatus.PENDING,
            RiderOffer.expires_at > now,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_active_offers_for_rider(
        self, rider_id: UUID, *, now: datetime
    ) -> list[RiderOffer]:
        stmt = (
            select(RiderOffer)
            .where(
                RiderOffer.rider_id == rider_id,
                RiderOffer.status == OfferStatus.PENDING,
                RiderOffer.expires_at > now,
            )
            .order_by(RiderOffer.created_at.desc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_offered_rider_ids_for_order(self, order_id: UUID) -> set[UUID]:
        stmt = select(RiderOffer.rider_id).where(RiderOffer.order_id == order_id)
        result = await self.session.execute(stmt)
        return set(result.scalars().all())

    async def list_expired_pending_offer_ids(
        self, *, now: datetime, limit: int = 50
    ) -> list[UUID]:
        stmt = (
            select(RiderOffer.id)
            .where(
                RiderOffer.status == OfferStatus.PENDING,
                RiderOffer.expires_at <= now,
            )
            .order_by(RiderOffer.expires_at.asc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def create(
        self,
        *,
        order_id: UUID,
        rider_id: UUID,
        expires_at: datetime,
        distance_km: float | None = None,
    ) -> RiderOffer:
        offer = RiderOffer(
            order_id=order_id,
            rider_id=rider_id,
            status=OfferStatus.PENDING,
            distance_km=distance_km,
            expires_at=expires_at,
        )
        self.session.add(offer)
        await self.session.flush()
        return offer

    async def expire_other_pending_offers_for_order(
        self,
        *,
        order_id: UUID,
        exclude_offer_id: UUID,
        now: datetime,
    ) -> None:
        stmt = (
            update(RiderOffer)
            .where(
                RiderOffer.order_id == order_id,
                RiderOffer.id != exclude_offer_id,
                RiderOffer.status == OfferStatus.PENDING,
            )
            .values(status=OfferStatus.EXPIRED, responded_at=now)
        )
        await self.session.execute(stmt)
