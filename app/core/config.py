from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    APP_NAME: str = "Tomato Live API"
    APP_ENV: str = "development"
    DEBUG: bool = True
    API_V1_PREFIX: str = "/api"

    # Security / JWT
    JWT_SECRET_KEY: str = "dev-only-insecure-secret-key-change-in-production-32bytes"
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://tomato:tomato@localhost:5432/tomato_live"
    SYNC_DATABASE_URL: str | None = None
    DB_ECHO: bool = False
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_ENABLED: bool = True

    # CORS
    CORS_ORIGINS: Annotated[list[str], NoDecode] = [
        "http://localhost:3000",
        "http://localhost:5173",
        "http://127.0.0.1:3000",
    ]

    # Idempotency
    IDEMPOTENCY_KEY_TTL_HOURS: int = 24

    # Payment Webhook (Phase 2)
    PAYMENT_WEBHOOK_SECRET: str = "whsec_aiopen_r2_test"
    PAYMENT_WEBHOOK_TOLERANCE_SECONDS: int = 300

    # Rider Location & Dispatch Engine (Phase 2)
    RIDER_OFFLINE_AFTER_SECONDS: int = 60
    RIDER_DB_SYNC_INTERVAL_SECONDS: int = 30
    DISPATCH_SEARCH_RADIUS_KM: float = 10.0
    DISPATCH_OFFER_TTL_SECONDS: int = 30
    DISPATCH_RETRY_BASE_SECONDS: int = 5
    DISPATCH_RETRY_MAX_SECONDS: int = 60
    OUTBOX_BATCH_SIZE: int = 20
    OUTBOX_POLL_INTERVAL_SECONDS: float = 1.0

    # Evaluation endpoints (must remain false in production)
    ENABLE_EVAL_ENDPOINTS: bool = False

    # Phase 3: Real-time SSE Tracking & ETA
    SSE_HEARTBEAT_SECONDS: float = 15.0
    SSE_HISTORY_MAX_EVENTS: int = 50
    SSE_HISTORY_TTL_SECONDS: int = 3600
    ETA_AVG_SPEED_KMH: float = 24.0
    ETA_ROAD_DISTANCE_FACTOR: float = 1.3
    ETA_PREP_BUFFER_MINUTES: int = 10

    # Phase 3: Delay classification thresholds (minutes)
    DELAY_PAYMENT_MINUTES: int = 5
    DELAY_PREP_MINUTES: int = 20
    DELAY_ASSIGNMENT_MINUTES: int = 5
    DELAY_DELIVERY_MINUTES: int = 30

    # Phase 3: Gemini AI Support (function calling)
    GEMINI_API_KEY: str | None = None
    GEMINI_MODEL: str = "gemini-2.0-flash"
    GEMINI_TIMEOUT_SECONDS: float = 12.0

    # Phase 4: Outbox Reliability & Dead-Letter Queue
    OUTBOX_MAX_ATTEMPTS: int = 5
    OUTBOX_RETRY_BASE_SECONDS: int = 5
    OUTBOX_RETRY_MAX_SECONDS: int = 120

    # Phase 4: Evaluation Safety Limits
    EVAL_MAX_RIDERS: int = 500
    EVAL_MAX_RESTAURANTS: int = 100
    EVAL_MAX_CUSTOMERS: int = 500

    # Phase 4: Redis Rate Limiting (requests per window_seconds)
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_WINDOW_SECONDS: int = 60
    RATE_LIMIT_LOGIN: int = 20
    RATE_LIMIT_REGISTER: int = 15
    RATE_LIMIT_ORDERS: int = 60
    RATE_LIMIT_RIDER_LOCATION: int = 60  # Allows 5s GPS pings (12/min) with generous headroom
    RATE_LIMIT_SUPPORT_AI: int = 20
    RATE_LIMIT_WEBHOOK: int = 300

    # Phase 4: Observability Metrics
    METRICS_ENABLED: bool = True

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        """Normalize Render/Heroku postgres:// or postgresql:// URLs to asyncpg.

        Also converts libpq's `?sslmode=...` parameter into asyncpg's `?ssl=...`
        so external Render PostgreSQL connection strings work without TypeError.
        """
        if isinstance(value, str):
            url = value.strip()
            if url.startswith("postgres://"):
                url = url.replace("postgres://", "postgresql+asyncpg://", 1)
            elif url.startswith("postgresql://") and "+asyncpg" not in url:
                url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
            if "+asyncpg" in url and "sslmode=" in url:
                url = url.replace("sslmode=", "ssl=")
            return url
        return value

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return list(value)

    @property
    def is_sqlite(self) -> bool:
        return self.DATABASE_URL.startswith("sqlite")

    @property
    def alembic_database_url(self) -> str:
        """Return async or explicit sync database URL for Alembic migrations."""
        if self.SYNC_DATABASE_URL:
            return self.SYNC_DATABASE_URL
        return self.DATABASE_URL


@lru_cache
def get_settings() -> Settings:
    """Cached singleton settings instance."""
    return Settings()


settings = get_settings()
