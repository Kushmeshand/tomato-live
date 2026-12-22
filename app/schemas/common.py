from __future__ import annotations

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str = Field(..., examples=["IDEMPOTENCY_CONFLICT"])
    message: str = Field(..., examples=["Idempotency key was reused with a different payload."])


class ErrorResponse(BaseModel):
    error: ErrorDetail
