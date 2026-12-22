from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.api.routes.health import router as health_router
from app.api.routes.metrics import router as metrics_router
from app.core.config import settings
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, correlation_id_var
from app.core.metrics import metrics
from app.core.redis import close_redis, init_redis
from app.db.session import dispose_engine

request_logger = logging.getLogger("tomato_live.http")
security_logger = logging.getLogger("tomato_live.security")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    configure_logging(debug=settings.DEBUG)
    if settings.APP_ENV.lower() == "production":
        if "dev-only" in settings.JWT_SECRET_KEY or "change-me" in settings.JWT_SECRET_KEY:
            security_logger.warning("Insecure default JWT_SECRET_KEY detected in production environment.")
        if settings.PAYMENT_WEBHOOK_SECRET == "whsec_aiopen_r2_test":
            security_logger.warning("Test PAYMENT_WEBHOOK_SECRET detected in production environment.")
    await init_redis()
    try:
        yield
    finally:
        await close_redis()
        await dispose_engine()


def create_app() -> FastAPI:
    """Application factory creating and configuring the FastAPI instance."""
    application = FastAPI(
        title=settings.APP_NAME,
        description=(
            "Tomato Live food delivery order dispatch, live SSE tracking, ETA, and "
            "grounded AI support backend."
        ),
        version="0.3.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def correlation_and_logging_middleware(request: Request, call_next):
        incoming_cid = request.headers.get("X-Request-ID")
        cid = incoming_cid.strip() if incoming_cid and incoming_cid.strip() else str(uuid4())
        token = correlation_id_var.set(cid)
        started = time.perf_counter()
        try:
            response = await call_next(request)
            duration_s = time.perf_counter() - started
            latency_ms = round(duration_s * 1000, 2)
            response.headers["X-Request-ID"] = cid
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "no-referrer"
            route_path = request.scope.get("route").path if request.scope.get("route") else request.url.path
            metrics.inc(
                "tomato_http_requests_total",
                "Total HTTP requests served.",
                labels={"method": request.method, "path": route_path, "status": str(response.status_code)},
            )
            metrics.observe(
                "tomato_http_request_duration_seconds",
                "HTTP request duration in seconds.",
                duration_s,
                labels={"method": request.method, "path": route_path},
            )
            request_logger.info(
                "HTTP request completed",
                extra={
                    "event": "http_request",
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "latency_ms": latency_ms,
                },
            )
            return response
        finally:
            correlation_id_var.reset(token)

    # Per Fetch/CORS spec, allow_credentials=True cannot be combined with wildcard "*".
    allow_credentials = "*" not in settings.CORS_ORIGINS
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=allow_credentials,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Idempotency-Replayed", "X-Request-ID"],
    )

    register_exception_handlers(application)

    application.include_router(health_router)
    application.include_router(metrics_router)
    application.include_router(api_router, prefix=settings.API_V1_PREFIX)
    return application


app = create_app()
