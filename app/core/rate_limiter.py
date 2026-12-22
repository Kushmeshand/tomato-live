from __future__ import annotations

import logging
import time

from fastapi import Depends, Request
from redis.asyncio import Redis

from app.core.config import settings
from app.core.errors import AppError
from app.core.redis import get_redis

logger = logging.getLogger("tomato_live.ratelimit")


async def check_rate_limit(
    *,
    redis: Redis | None,
    scope: str,
    identifier: str,
    limit: int,
    window_seconds: int,
    fail_closed: bool = False,
) -> None:
    """Atomic Redis fixed-window rate limiter using INCR + EXPIRE."""
    if not settings.RATE_LIMIT_ENABLED or limit <= 0:
        return

    if redis is None:
        if fail_closed:
            raise AppError(
                code="RATE_LIMITER_UNAVAILABLE",
                message="Rate limiting service is temporarily unavailable.",
                status_code=503,
            )
        return

    bucket = int(time.time() // max(1, window_seconds))
    key = f"rl:{scope}:{identifier}:{bucket}"
    retry_after = max(1, window_seconds - (int(time.time()) % max(1, window_seconds)))

    try:
        count = int(await redis.incr(key))
        if count == 1:
            await redis.expire(key, window_seconds)
    except Exception as exc:  # pragma: no cover - network dependent
        logger.warning(
            "Rate limiter Redis error; applying fail policy",
            extra={"event": "rate_limit_error", "scope": scope, "fail_closed": fail_closed, "error": str(exc)},
        )
        if fail_closed:
            raise AppError(
                code="RATE_LIMITER_UNAVAILABLE",
                message="Rate limiting service is temporarily unavailable.",
                status_code=503,
            ) from exc
        return

    if count > limit:
        logger.info(
            "Rate limit exceeded",
            extra={"event": "rate_limit_exceeded", "scope": scope, "limit": limit},
        )
        raise AppError(
            code="RATE_LIMITED",
            message=f"Rate limit exceeded for '{scope}'. Retry after {retry_after} seconds.",
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit_ip(
    scope: str,
    limit_getter,
    *,
    fail_closed: bool = False,
):
    """FastAPI dependency limiting requests per client IP."""

    async def _dep(
        request: Request,
        redis: Redis | None = Depends(get_redis),
    ) -> None:
        await check_rate_limit(
            redis=redis,
            scope=scope,
            identifier=f"ip:{_client_ip(request)}",
            limit=int(limit_getter()),
            window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
            fail_closed=fail_closed,
        )

    return _dep
