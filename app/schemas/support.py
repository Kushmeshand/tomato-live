from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class SupportAskRequest(BaseModel):
    order_id: UUID
    question: str = Field(..., min_length=2, max_length=1000)


class SupportAskResponse(BaseModel):
    order_id: UUID
    answer: str
    mode: str = Field(..., description="'gemini' or 'fallback'")
    used_tools: list[str]
    delay_analysis: dict[str, Any] | None = None
