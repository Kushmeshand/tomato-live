from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.common import ErrorResponse
from app.schemas.restaurant import RestaurantCreateRequest, RestaurantResponse
from app.services.restaurant_service import RestaurantService

router = APIRouter(prefix="/restaurants", tags=["Restaurants"])


@router.post(
    "",
    response_model=RestaurantResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="Create a restaurant with its authoritative menu catalog",
)
async def create_restaurant(
    payload: RestaurantCreateRequest,
    current_user: User = Depends(require_roles(UserRole.RESTAURANT, UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> RestaurantResponse:
    restaurant = await RestaurantService(db).create_restaurant(
        owner=current_user,
        payload=payload,
    )
    return RestaurantResponse.model_validate(restaurant)


@router.get(
    "",
    response_model=list[RestaurantResponse],
    summary="List active restaurants",
)
async def list_restaurants(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> list[RestaurantResponse]:
    restaurants = await RestaurantService(db).list_restaurants(limit=limit, offset=offset)
    return [RestaurantResponse.model_validate(r) for r in restaurants]


@router.get(
    "/{restaurant_id}",
    response_model=RestaurantResponse,
    responses={404: {"model": ErrorResponse}},
    summary="Get restaurant details and menu",
)
async def get_restaurant(
    restaurant_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> RestaurantResponse:
    restaurant = await RestaurantService(db).get_restaurant(restaurant_id)
    return RestaurantResponse.model_validate(restaurant)
