from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import WebhookEventStatus
from app.models.webhook_event import WebhookEvent


class WebhookRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_event_id(self, event_id: str) -> WebhookEvent | None:
        stmt = select(WebhookEvent).where(WebhookEvent.event_id == event_id)
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create(
        self,
        *,
        event_id: str,
        event_type: str,
        order_id: UUID | None,
        status: WebhookEventStatus,
        payload_hash: str,
        processing_note: str | None = None,
        processed_at: datetime | None = None,
    ) -> WebhookEvent:
        record = WebhookEvent(
            event_id=event_id,
            event_type=event_type,
            order_id=order_id,
            status=status,
            payload_hash=payload_hash,
            processing_note=processing_note,
            processed_at=processed_at,
        )
        self.session.add(record)
        await self.session.flush()
        return record
