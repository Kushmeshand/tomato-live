from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.rate_limiter import rate_limit_ip
from app.core.redis import get_redis
from app.db.session import get_db
from app.models.user import User
from app.schemas.common import ErrorResponse
from app.schemas.payment import (
    InitiatePaymentRequest,
    InitiatePaymentResponse,
    PaymentWebhookResponse,
)
from app.services.payment_service import PaymentService

router = APIRouter(prefix="/payments", tags=["Payments"])


@router.post(
    "/initiate",
    response_model=InitiatePaymentResponse,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="Create or retrieve a mock payment intent for local testing",
)
async def initiate_payment(
    payload: InitiatePaymentRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> InitiatePaymentResponse:
    return await PaymentService(db).initiate_payment(
        order_id=payload.order_id,
        actor=current_user,
    )


@router.post(
    "/webhook",
    response_model=PaymentWebhookResponse,
    dependencies=[Depends(rate_limit_ip("payment_webhook", lambda: settings.RATE_LIMIT_WEBHOOK))],
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
    summary="Handle signed payment provider webhook events (idempotent HMAC-SHA256)",
)
async def payment_webhook(
    request: Request,
    x_signature: str | None = Header(default=None, alias="X-Signature"),
    db: AsyncSession = Depends(get_db),
    redis: Redis | None = Depends(get_redis),
) -> PaymentWebhookResponse:
    # Read EXACT raw bytes BEFORE any JSON parsing so HMAC-SHA256 verification is exact.
    raw_body = await request.body()
    return await PaymentService(db, redis=redis).process_webhook(
        raw_body=raw_body,
        signature_header=x_signature,
    )
