from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.rate_limiter import check_rate_limit
from app.core.redis import get_redis
from app.db.session import get_db
from app.models.user import User
from app.schemas.common import ErrorResponse
from app.schemas.rider import (
    OfferActionResponse,
    RiderLocationRequest,
    RiderLocationResponse,
    RiderOffersListResponse,
)
from app.services.dispatch_service import DispatchService
from app.services.location_service import LocationService

router = APIRouter(prefix="/riders", tags=["Riders"])


@router.post(
    "/{rider_id}/location",
    response_model=RiderLocationResponse,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
    },
    summary="Update rider live GPS coordinates in Redis GEO (supports 5s pings)",
)
async def update_rider_location(
    rider_id: UUID,
    payload: RiderLocationRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> RiderLocationResponse:
    await check_rate_limit(
        redis=redis,
        scope="rider_location",
        identifier=f"rider:{rider_id}",
        limit=settings.RATE_LIMIT_RIDER_LOCATION,
        window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
    )
    return await LocationService(db, redis=redis).update_rider_location(
        rider_id=rider_id,
        lat=payload.lat,
        lng=payload.lng,
        actor=current_user,
    )


@router.get(
    "/{rider_id}/offers",
    response_model=RiderOffersListResponse,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
    },
    summary="List active pending dispatch offers for a rider",
)
async def list_rider_offers(
    rider_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> RiderOffersListResponse:
    offers = await DispatchService(db, redis=redis).list_active_offers_for_rider(
        rider_id=rider_id,
        actor=current_user,
    )
    return RiderOffersListResponse(offers=offers)


@router.post(
    "/{rider_id}/offers/{offer_id}/accept",
    response_model=OfferActionResponse,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="Atomically accept a pending dispatch offer (row-locked & capacity-safe)",
)
async def accept_rider_offer(
    rider_id: UUID,
    offer_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> OfferActionResponse:
    return await DispatchService(db, redis=redis).accept_offer(
        rider_id=rider_id,
        offer_id=offer_id,
        actor=current_user,
    )


@router.post(
    "/{rider_id}/offers/{offer_id}/reject",
    response_model=OfferActionResponse,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="Reject a pending dispatch offer and trigger next-rider dispatch retry",
)
async def reject_rider_offer(
    rider_id: UUID,
    offer_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> OfferActionResponse:
    return await DispatchService(db, redis=redis).reject_offer(
        rider_id=rider_id,
        offer_id=offer_id,
        actor=current_user,
    )
