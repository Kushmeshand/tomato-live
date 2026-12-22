from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response, status
from fastapi.responses import StreamingResponse
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, require_roles
from app.core.config import settings
from app.core.errors import ValidationAppError
from app.core.metrics import metrics
from app.core.rate_limiter import check_rate_limit
from app.core.redis import get_redis
from app.db.session import get_db
from app.models.enums import UserRole
from app.models.user import User
from app.schemas.common import ErrorResponse
from app.schemas.order import CreateOrderRequest, OrderResponse, UpdateOrderStatusRequest
from app.services.eta_service import ETAService
from app.services.order_service import OrderService
from app.services.tracking_events import (
    format_sse,
    get_events_since,
    tracking_channel,
)

logger = logging.getLogger("tomato_live.sse")

router = APIRouter(prefix="/orders", tags=["Orders"])


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="Create a new order (idempotent, server-side total calculation)",
)
async def create_order(
    payload: CreateOrderRequest,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(require_roles(UserRole.CUSTOMER)),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> OrderResponse:
    await check_rate_limit(
        redis=redis,
        scope="order_create",
        identifier=f"user:{current_user.id}",
        limit=settings.RATE_LIMIT_ORDERS,
        window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
    )
    if idempotency_key is None or not idempotency_key.strip():
        raise ValidationAppError(
            code="MISSING_IDEMPOTENCY_KEY",
            message="The 'Idempotency-Key' header is required to create an order.",
        )

    order_response, status_code, replayed = await OrderService(db).create_order(
        user=current_user,
        payload=payload,
        idempotency_key=idempotency_key,
    )
    response.status_code = status_code
    response.headers["X-Idempotency-Replayed"] = "true" if replayed else "false"
    return order_response


@router.get(
    "/{order_id}",
    response_model=OrderResponse,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
    },
    summary="Get order details and tracking info",
)
async def get_order(
    order_id: UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> OrderResponse:
    return await OrderService(db, redis=redis).get_order(order_id=order_id, actor=current_user)


@router.post(
    "/{order_id}/status",
    response_model=OrderResponse,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="Transition order status according to role and state machine rules",
)
async def update_order_status(
    order_id: UUID,
    payload: UpdateOrderStatusRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> OrderResponse:
    return await OrderService(db, redis=redis).update_order_status(
        order_id=order_id,
        payload=payload,
        actor=current_user,
    )


@router.get(
    "/{order_id}/track",
    summary="Real-time order tracking stream via Server-Sent Events (SSE)",
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
    },
)
async def track_order_sse(
    order_id: UUID,
    request: Request,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> StreamingResponse:
    # 1. Authenticate & fetch initial snapshot using a short DB session,
    #    then CLOSE/ROLLBACK the read transaction BEFORE entering SSE streaming!
    service = OrderService(db, redis=redis)
    snapshot, rest_lat, rest_lng = await service.get_tracking_snapshot(
        order_id=order_id,
        actor=current_user,
    )
    await db.close()

    eta = ETAService().calculate_eta(
        order_status=snapshot.status,
        restaurant_lat=rest_lat,
        restaurant_lng=rest_lng,
        delivery_lat=snapshot.delivery_latitude,
        delivery_lng=snapshot.delivery_longitude,
        rider_lat=snapshot.rider.current_latitude if snapshot.rider else None,
        rider_lng=snapshot.rider.current_longitude if snapshot.rider else None,
    )

    connected_payload = {
        "order_id": str(snapshot.id),
        "status": snapshot.status.value,
        "payment_status": snapshot.payment_status.value,
        "rider_id": str(snapshot.rider_id) if snapshot.rider_id else None,
        "lat": snapshot.rider.current_latitude if snapshot.rider else None,
        "lng": snapshot.rider.current_longitude if snapshot.rider else None,
        "eta_minutes": eta.eta_minutes,
        "distance_basis": eta.distance_basis,
        "disclaimer": eta.disclaimer,
    }

    async def _event_stream() -> AsyncGenerator[str, None]:
        channel = tracking_channel(order_id)
        pubsub = None
        metrics.inc_gauge(
            "tomato_sse_active_connections",
            "Current active SSE tracking connections.",
            1.0,
        )
        logger.info(
            "SSE tracking stream opened",
            extra={
                "event": "sse_connected",
                "order_id": str(order_id),
                "user_id": str(current_user.id),
                "role": current_user.role.value,
            },
        )
        try:
            yield format_sse(event="connected", data=connected_payload)

            # Replay missed events if client reconnected with Last-Event-ID
            if last_event_id and redis is not None:
                missed = await get_events_since(
                    redis=redis,
                    order_id=order_id,
                    last_event_id=last_event_id,
                )
                for env in missed:
                    yield format_sse(
                        event=str(env.get("event", "message")),
                        data=dict(env.get("data") or {}),
                        event_id=env.get("id"),
                    )

            if redis is None:
                # Gracefully stay open emitting heartbeats if Redis is disabled
                while not await request.is_disconnected():
                    await asyncio.sleep(settings.SSE_HEARTBEAT_SECONDS)
                    yield format_sse(event="heartbeat", data={"order_id": str(order_id)})
                return

            pubsub = redis.pubsub()
            await pubsub.subscribe(channel)

            heartbeat_interval = settings.SSE_HEARTBEAT_SECONDS
            elapsed = 0.0
            poll_step = 0.25

            while not await request.is_disconnected():
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=poll_step,
                )
                if message and message.get("type") == "message":
                    raw = message.get("data")
                    text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                    try:
                        env = json.loads(text)
                        yield format_sse(
                            event=str(env.get("event", "message")),
                            data=dict(env.get("data") or {}),
                            event_id=env.get("id"),
                        )
                    except json.JSONDecodeError:
                        continue
                    elapsed = 0.0
                else:
                    elapsed += poll_step
                    if elapsed >= heartbeat_interval:
                        yield format_sse(event="heartbeat", data={"order_id": str(order_id)})
                        elapsed = 0.0
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - stream safety
            logger.warning(
                "SSE tracking stream error",
                extra={"event": "sse_error", "order_id": str(order_id), "error": str(exc)},
            )
        finally:
            metrics.inc_gauge(
                "tomato_sse_active_connections",
                "Current active SSE tracking connections.",
                -1.0,
            )
            if pubsub is not None:
                try:
                    await pubsub.unsubscribe(channel)
                    await pubsub.aclose()
                except Exception:
                    pass
            logger.info(
                "SSE tracking stream closed",
                extra={
                    "event": "sse_disconnected",
                    "order_id": str(order_id),
                    "user_id": str(current_user.id),
                },
            )

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
