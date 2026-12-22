from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_roles
from app.core.errors import NotFoundError
from app.db.session import get_db
from app.models.enums import OutboxStatus, UserRole
from app.models.outbox_event import OutboxEvent
from app.models.user import User
from app.repositories.outbox_repository import OutboxRepository

router = APIRouter(prefix="/admin", tags=["Admin / Observability"])


class OutboxEventItem(BaseModel):
    id: UUID
    aggregate_type: str
    aggregate_id: UUID
    event_type: str
    dedupe_key: str | None
    status: OutboxStatus
    attempts: int
    last_error: str | None
    payload: dict[str, Any]
    created_at: datetime
    published_at: datetime | None


@router.get(
    "/outbox/failed",
    response_model=list[OutboxEventItem],
    summary="Inspect failed or retrying outbox events (admin observability)",
)
async def list_failed_outbox_events(
    limit: int = Query(default=50, ge=1, le=200),
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> list[OutboxEventItem]:
    stmt = (
        select(OutboxEvent)
        .where((OutboxEvent.status == OutboxStatus.FAILED) | (OutboxEvent.attempts > 0))
        .order_by(OutboxEvent.updated_at.desc())
        .limit(limit)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return [
        OutboxEventItem(
            id=r.id,
            aggregate_type=r.aggregate_type,
            aggregate_id=r.aggregate_id,
            event_type=r.event_type,
            dedupe_key=r.dedupe_key,
            status=r.status,
            attempts=r.attempts,
            last_error=r.last_error,
            payload=r.payload,
            created_at=r.created_at,
            published_at=r.published_at,
        )
        for r in rows
    ]


@router.post(
    "/outbox/{event_id}/retry",
    response_model=OutboxEventItem,
    summary="Re-queue a dead-lettered FAILED outbox event for retry (admin only)",
)
async def retry_dead_letter_outbox_event(
    event_id: UUID,
    _admin: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> OutboxEventItem:
    repo = OutboxRepository(db)
    event = await repo.get_by_id(event_id)
    if event is None:
        raise NotFoundError(code="OUTBOX_EVENT_NOT_FOUND", message=f"Outbox event '{event_id}' not found.")

    event.status = OutboxStatus.PENDING
    event.attempts = 0
    event.next_retry_at = None
    event.last_error = None
    await db.commit()
    await db.refresh(event)
    return OutboxEventItem(
        id=event.id,
        aggregate_type=event.aggregate_type,
        aggregate_id=event.aggregate_id,
        event_type=event.event_type,
        dedupe_key=event.dedupe_key,
        status=event.status,
        attempts=event.attempts,
        last_error=event.last_error,
        payload=event.payload,
        created_at=event.created_at,
        published_at=event.published_at,
    )
