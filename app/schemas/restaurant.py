from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class MenuItemSchema(BaseModel):
    id: str = Field(..., min_length=1, max_length=100)
    name: str = Field(..., min_length=1, max_length=200)
    price: Decimal = Field(..., gt=0, decimal_places=2)
    is_available: bool = True
    category: str = Field(default="Mains", max_length=100)


class RestaurantCreateRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=200)
    slug: str | None = Field(default=None, min_length=2, max_length=220)
    address: str = Field(..., min_length=5, max_length=500)
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)
    menu: list[MenuItemSchema] = Field(..., min_length=1)


class RestaurantResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    owner_id: UUID
    name: str
    slug: str
    address: str
    latitude: float
    longitude: float
    is_active: bool
    menu: list[MenuItemSchema]
    created_at: datetime
