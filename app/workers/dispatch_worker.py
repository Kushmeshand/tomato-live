"""ARQ background worker for async dispatch, outbox publishing, expiry & rider cleanup.

Start worker with:
    arq app.workers.dispatch_worker.WorkerSettings
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from arq import cron
from arq.connections import RedisSettings
from redis.asyncio import Redis

from app.core.config import settings
from app.core.metrics import metrics
from app.core.redis import close_redis, init_redis
from app.db.session import AsyncSessionLocal, dispose_engine
from app.models.enums import OutboxStatus
from app.models.mixins import utc_now
from app.repositories.outbox_repository import OutboxRepository
from app.services.dispatch_service import DISPATCH_EVENT_TYPE, DispatchService
from app.services.location_service import LocationService

logger = logging.getLogger("tomato_live.worker")


async def dispatch_order_job(
    ctx: dict[str, Any],
    order_id: str,
    attempt: int = 0,
) -> dict[str, Any]:
    """ARQ job: dispatch an eligible nearest rider for a READY order."""
    redis: Redis | None = ctx.get("redis_client")
    arq_pool = ctx.get("redis")
    try:
        async with AsyncSessionLocal() as session:
            service = DispatchService(session, redis=redis)
            outcome = await service.dispatch_order(order_id=UUID(order_id), attempt=attempt)
        metrics.inc(
            "tomato_dispatch_jobs_processed_total",
            "Total dispatch background jobs processed.",
            labels={"action": outcome.action},
        )
    except Exception as exc:
        metrics.inc("tomato_dispatch_failures_total", "Total dispatch job failures.")
        logger.exception(
            "Dispatch job failed",
            extra={"event": "dispatch_job_failed", "order_id": order_id, "attempt": attempt, "error": str(exc)},
        )
        raise

    # Schedule deterministic expiry job when an offer is created.
    if outcome.action == "offer_created" and outcome.offer_id is not None and arq_pool is not None:
        await arq_pool.enqueue_job(
            "expire_offer_job",
            str(outcome.offer_id),
            _job_id=f"expire:{outcome.offer_id}",
            _defer_by=settings.DISPATCH_OFFER_TTL_SECONDS,
        )
    # Schedule bounded exponential backoff retry when no rider is available.
    elif (
        outcome.action == "retry_scheduled"
        and outcome.retry_after_seconds is not None
        and outcome.next_attempt is not None
        and arq_pool is not None
    ):
        await arq_pool.enqueue_job(
            "dispatch_order_job",
            str(outcome.order_id),
            outcome.next_attempt,
            _job_id=f"dispatch:{outcome.order_id}:attempt:{outcome.next_attempt}",
            _defer_by=outcome.retry_after_seconds,
        )

    return {
        "order_id": str(outcome.order_id),
        "action": outcome.action,
        "offer_id": str(outcome.offer_id) if outcome.offer_id else None,
        "rider_id": str(outcome.rider_id) if outcome.rider_id else None,
    }


async def expire_offer_job(ctx: dict[str, Any], offer_id: str) -> dict[str, Any]:
    """ARQ deferred job: expire a PENDING offer after its 30s TTL and queue retry."""
    redis: Redis | None = ctx.get("redis_client")
    async with AsyncSessionLocal() as session:
        service = DispatchService(session, redis=redis)
        outcome = await service.expire_offer(offer_id=UUID(offer_id))
    return {
        "offer_id": offer_id,
        "action": outcome.action if outcome else "missing",
    }


async def publish_outbox_events(ctx: dict[str, Any]) -> int:
    """Cron relay: move committed OutboxEvent rows onto the ARQ Redis queue."""
    arq_pool = ctx.get("redis")
    if arq_pool is None:
        return 0

    published = 0
    async with AsyncSessionLocal() as session:
        repo = OutboxRepository(session)
        events = await repo.claim_pending_batch(limit=settings.OUTBOX_BATCH_SIZE)
        for event in events:
            try:
                if event.event_type == DISPATCH_EVENT_TYPE:
                    await arq_pool.enqueue_job(
                        "dispatch_order_job",
                        str(event.payload["order_id"]),
                        int(event.payload.get("attempt", 0)),
                        _job_id=event.dedupe_key or f"outbox:{event.id}",
                    )
                event.status = OutboxStatus.PUBLISHED
                event.published_at = utc_now()
                event.last_error = None
                published += 1
            except Exception as exc:  # pragma: no cover - network dependent
                repo.record_publish_failure(event, exc)
                metrics.inc("tomato_dispatch_failures_total", "Total dispatch job failures.")
                logger.exception(
                    "Failed publishing outbox event",
                    extra={
                        "event": "outbox_publish_failed",
                        "outbox_event_id": str(event.id),
                        "attempts": event.attempts,
                        "status": event.status.value,
                        "error": str(exc),
                    },
                )
        await session.commit()
    return published


async def sweep_expired_offers(ctx: dict[str, Any]) -> int:
    """Safety-net cron: recover expired offers missed during worker downtime/restart."""
    redis: Redis | None = ctx.get("redis_client")
    async with AsyncSessionLocal() as session:
        return await DispatchService(session, redis=redis).sweep_expired_offers()


async def cleanup_stale_riders(ctx: dict[str, Any]) -> int:
    """Cron: mark riders silent for > 60 seconds offline in Redis GEO and PostgreSQL."""
    redis: Redis | None = ctx.get("redis_client")
    async with AsyncSessionLocal() as session:
        return await LocationService(session, redis=redis).cleanup_stale_riders()


async def startup(ctx: dict[str, Any]) -> None:
    ctx["redis_client"] = await init_redis()
    logger.info("Tomato Live ARQ dispatch worker started.")


async def shutdown(ctx: dict[str, Any]) -> None:
    await close_redis()
    await dispose_engine()
    logger.info("Tomato Live ARQ dispatch worker stopped.")


class WorkerSettings:
    functions = [
        dispatch_order_job,
        expire_offer_job,
    ]
    cron_jobs = [
        cron(publish_outbox_events, second=set(range(0, 60, 2)), unique=True),
        cron(sweep_expired_offers, second=set(range(0, 60, 5)), unique=True),
        cron(cleanup_stale_riders, second={0, 15, 30, 45}, unique=True),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    max_jobs = 20
    job_timeout = 30
