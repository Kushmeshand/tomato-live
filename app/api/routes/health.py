from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.core.config import settings
from app.core.redis import check_redis_health
from app.db.session import check_db_health
from app.schemas.health import HealthResponse

router = APIRouter(tags=["Health"])


@router.get("/health", response_model=HealthResponse, summary="Service health check")
async def health_check(response: Response) -> HealthResponse:
    db_status = await check_db_health()
    redis_status = await check_redis_health()

    overall = "ok"
    if db_status != "ok":
        overall = "unhealthy"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    elif redis_status == "unavailable":
        overall = "degraded"

    return HealthResponse(
        status=overall,
        service=settings.APP_NAME,
        environment=settings.APP_ENV,
        database=db_status,
        redis=redis_status,
    )
