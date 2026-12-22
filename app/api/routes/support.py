from __future__ import annotations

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
from app.schemas.support import SupportAskRequest, SupportAskResponse
from app.services.support_service import SupportService

router = APIRouter(prefix="/support", tags=["AI Support"])


@router.post(
    "/ask",
    response_model=SupportAskResponse,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
    },
    summary="Ask grounded AI support assistant about an authorized order",
)
async def ask_support(
    payload: SupportAskRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> SupportAskResponse:
    await check_rate_limit(
        redis=redis,
        scope="support_ai",
        identifier=f"user:{current_user.id}",
        limit=settings.RATE_LIMIT_SUPPORT_AI,
        window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
    )
    return await SupportService(db, redis=redis).ask(
        order_id=payload.order_id,
        question=payload.question,
        actor=current_user,
    )
