from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from redis.asyncio import Redis

from app.core.config import settings

logger = logging.getLogger("tomato_live.tracking")


def tracking_channel(order_id: UUID | str) -> str:
    """Order-specific Redis Pub/Sub channel."""
    return f"order:{order_id}:tracking"


def tracking_history_key(order_id: UUID | str) -> str:
    """Bounded Redis list holding recent events for Last-Event-ID replay."""
    return f"order:{order_id}:tracking:history"


def format_sse(
    *,
    event: str,
    data: dict[str, Any],
    event_id: str | None = None,
) -> str:
    """Serialize a single Server-Sent Event frame."""
    lines: list[str] = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, default=str, separators=(',', ':'))}")
    return "\n".join(lines) + "\n\n"


async def publish_tracking_event(
    *,
    redis: Redis | None,
    order_id: UUID | str,
    event: str,
    data: dict[str, Any],
    event_id: str | None = None,
) -> str | None:
    """Publish a real-time tracking event ONLY AFTER DB commit.

    Saves to a bounded replay buffer for Last-Event-ID support and publishes
    on Redis Pub/Sub channel `order:{order_id}:tracking`.
    """
    if redis is None:
        return None

    eid = event_id or f"{int(datetime.now(UTC).timestamp() * 1000)}-{uuid4().hex[:8]}"
    envelope = {
        "id": eid,
        "event": event,
        "data": data,
        "timestamp": datetime.now(UTC).isoformat(),
    }
    serialized = json.dumps(envelope, default=str, separators=(",", ":"))
    channel = tracking_channel(order_id)
    history_key = tracking_history_key(order_id)

    try:
        pipe = redis.pipeline(transaction=False)
        pipe.rpush(history_key, serialized)
        pipe.ltrim(history_key, -settings.SSE_HISTORY_MAX_EVENTS, -1)
        pipe.expire(history_key, settings.SSE_HISTORY_TTL_SECONDS)
        pipe.publish(channel, serialized)
        await pipe.execute()
        logger.debug(
            "Published tracking event",
            extra={
                "event": "tracking_event_published",
                "order_id": str(order_id),
                "tracking_event": event,
                "event_id": eid,
            },
        )
        return eid
    except Exception as exc:  # pragma: no cover - network dependent
        logger.warning(
            "Failed to publish tracking event to Redis",
            extra={
                "event": "tracking_publish_failed",
                "order_id": str(order_id),
                "tracking_event": event,
                "error": str(exc),
            },
        )
        return None


async def get_events_since(
    *,
    redis: Redis | None,
    order_id: UUID | str,
    last_event_id: str,
) -> list[dict[str, Any]]:
    """Return buffered tracking events strictly after last_event_id (if still in buffer)."""
    if redis is None or not last_event_id:
        return []
    try:
        raw_items = await redis.lrange(tracking_history_key(order_id), 0, -1)
    except Exception as exc:  # pragma: no cover - network dependent
        logger.warning("Failed reading tracking history buffer: %s", exc)
        return []

    parsed: list[dict[str, Any]] = []
    for item in raw_items:
        text = item.decode("utf-8") if isinstance(item, bytes) else str(item)
        try:
            parsed.append(json.loads(text))
        except json.JSONDecodeError:
            continue

    for idx, env in enumerate(parsed):
        if env.get("id") == last_event_id:
            return parsed[idx + 1 :]
    return []
