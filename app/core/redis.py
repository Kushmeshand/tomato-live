from __future__ import annotations

import logging

from redis.asyncio import Redis

from app.core.config import settings

logger = logging.getLogger("tomato_live.redis")

_redis_client: Redis | None = None


async def init_redis() -> Redis | None:
    """Initialize the shared async Redis client if Redis is enabled."""
    global _redis_client
    if not settings.REDIS_ENABLED:
        logger.info("Redis is disabled via configuration.")
        return None
    if _redis_client is None:
        _redis_client = Redis.from_url(
            settings.REDIS_URL,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    return _redis_client


async def get_redis() -> Redis | None:
    """Return the shared Redis client instance (may be None if disabled)."""
    return _redis_client


async def check_redis_health() -> str:
    """Ping Redis and return 'ok', 'disabled', or 'unavailable'."""
    if not settings.REDIS_ENABLED:
        return "disabled"
    client = _redis_client
    if client is None:
        return "unavailable"
    try:
        await client.ping()
        return "ok"
    except Exception as exc:  # pragma: no cover - network dependent
        logger.warning("Redis health check failed: %s", exc)
        return "unavailable"


async def close_redis() -> None:
    """Gracefully close the shared Redis connection pool."""
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None
