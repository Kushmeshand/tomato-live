from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.enums import OutboxStatus
from app.models.mixins import utc_now
from app.models.outbox_event import OutboxEvent


def compute_outbox_backoff_seconds(attempts: int) -> int:
    delay = settings.OUTBOX_RETRY_BASE_SECONDS * (2 ** max(0, attempts - 1))
    return min(delay, settings.OUTBOX_RETRY_MAX_SECONDS)


class OutboxRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, event_id: UUID) -> OutboxEvent | None:
        stmt = select(OutboxEvent).where(OutboxEvent.id == event_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_by_dedupe_key(self, dedupe_key: str) -> OutboxEvent | None:
        stmt = select(OutboxEvent).where(OutboxEvent.dedupe_key == dedupe_key)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        aggregate_type: str,
        aggregate_id: UUID,
        event_type: str,
        payload: dict[str, object],
        dedupe_key: str | None = None,
    ) -> OutboxEvent:
        event = OutboxEvent(
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            payload=payload,
            dedupe_key=dedupe_key,
            status=OutboxStatus.PENDING,
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def claim_pending_batch(
        self,
        *,
        limit: int = 20,
        now: datetime | None = None,
    ) -> list[OutboxEvent]:
        """Select ready-to-publish pending outbox rows (SKIP LOCKED on PostgreSQL)."""
        current = now or utc_now()
        stmt = (
            select(OutboxEvent)
            .where(
                OutboxEvent.status == OutboxStatus.PENDING,
                (OutboxEvent.next_retry_at.is_(None)) | (OutboxEvent.next_retry_at <= current),
            )
            .order_by(OutboxEvent.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    @staticmethod
    def record_publish_failure(event: OutboxEvent, error: Exception | str, *, now: datetime | None = None) -> None:
        """Apply exponential backoff retry or move to dead-letter FAILED status."""
        current = now or utc_now()
        event.attempts += 1
        event.last_error = str(error)[:500]
        if event.attempts >= settings.OUTBOX_MAX_ATTEMPTS:
            event.status = OutboxStatus.FAILED
            event.next_retry_at = None
        else:
            backoff = compute_outbox_backoff_seconds(event.attempts)
            event.next_retry_at = current + timedelta(seconds=backoff)
