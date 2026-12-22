from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
import re
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, ForbiddenError, NotFoundError
from app.models.enums import UserRole
from app.models.restaurant import Restaurant
from app.models.user import User
from app.repositories.restaurant_repository import RestaurantRepository
from app.schemas.restaurant import RestaurantCreateRequest


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.strip().lower()).strip("-")
    return slug or f"restaurant-{uuid4().hex[:8]}"


class RestaurantService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.restaurant_repo = RestaurantRepository(session)

    async def create_restaurant(
        self,
        *,
        owner: User,
        payload: RestaurantCreateRequest,
    ) -> Restaurant:
        if owner.role not in {UserRole.RESTAURANT, UserRole.ADMIN}:
            raise ForbiddenError(
                code="FORBIDDEN",
                message="Only restaurant owners or admins can create restaurants.",
            )

        slug = _slugify(payload.slug or payload.name)
        existing = await self.restaurant_repo.get_by_slug(slug)
        if existing is not None:
            if payload.slug is not None:
                raise ConflictError(
                    code="SLUG_ALREADY_EXISTS",
                    message=f"Restaurant slug '{slug}' is already in use.",
                )
            slug = f"{slug}-{uuid4().hex[:6]}"

        # Store Decimal prices as strings in JSON so precision is never lost to float rounding.
        menu_json = [
            {
                "id": item.id.strip(),
                "name": item.name.strip(),
                "price": str(item.price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)),
                "is_available": item.is_available,
                "category": item.category.strip(),
            }
            for item in payload.menu
        ]

        # Guard against duplicate menu item IDs within the same restaurant catalog.
        seen_ids: set[str] = set()
        for item in menu_json:
            if item["id"] in seen_ids:
                raise ConflictError(
                    code="DUPLICATE_MENU_ITEM_ID",
                    message=f"Duplicate menu item id '{item['id']}' in menu catalog.",
                )
            seen_ids.add(item["id"])

        try:
            restaurant = await self.restaurant_repo.create(
                owner_id=owner.id,
                name=payload.name,
                slug=slug,
                address=payload.address,
                latitude=payload.latitude,
                longitude=payload.longitude,
                menu=menu_json,
            )
            await self.session.commit()
            await self.session.refresh(restaurant)
            return restaurant
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConflictError(
                code="RESTAURANT_CONFLICT",
                message="Could not create restaurant due to a uniqueness conflict.",
            ) from exc

    async def list_restaurants(self, *, limit: int = 50, offset: int = 0) -> list[Restaurant]:
        return await self.restaurant_repo.list_active(limit=limit, offset=offset)

    async def get_restaurant(self, restaurant_id: UUID) -> Restaurant:
        restaurant = await self.restaurant_repo.get_by_id(restaurant_id)
        if restaurant is None:
            raise NotFoundError(
                code="RESTAURANT_NOT_FOUND",
                message=f"Restaurant '{restaurant_id}' was not found.",
            )
        return restaurant
