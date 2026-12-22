from __future__ import annotations

from fastapi import APIRouter, Response

from app.core.config import settings
from app.core.errors import NotFoundError
from app.core.metrics import metrics

router = APIRouter(tags=["Metrics"])


@router.get(
    "/metrics",
    summary="Prometheus-compatible operational metrics exposition",
)
async def prometheus_metrics() -> Response:
    if not settings.METRICS_ENABLED:
        raise NotFoundError(code="NOT_FOUND", message="Metrics endpoint is disabled.")
    body = metrics.render_prometheus()
    return Response(content=body, media_type="text/plain; version=0.0.4; charset=utf-8")
