from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from app.core.config import Settings
from app.main import create_app


def test_database_url_normalization_handles_render_sslmode() -> None:
    s1 = Settings(DATABASE_URL="postgres://u:p%2B1@dpg-x.render.com/db?sslmode=require")
    assert s1.DATABASE_URL == "postgresql+asyncpg://u:p%2B1@dpg-x.render.com/db?ssl=require"

    s2 = Settings(DATABASE_URL="postgresql://u:p@host:5432/db?sslmode=prefer")
    assert s2.DATABASE_URL == "postgresql+asyncpg://u:p@host:5432/db?ssl=prefer"

    s3 = Settings(DATABASE_URL="postgresql+asyncpg://u:p@host:5432/db")
    assert s3.DATABASE_URL == "postgresql+asyncpg://u:p@host:5432/db"


def test_cors_disables_credentials_with_wildcard_origin() -> None:
    from app.core.config import settings

    old = settings.CORS_ORIGINS
    settings.CORS_ORIGINS = ["*"]
    try:
        app = create_app()
        cors_mw = next(m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware")
        assert cors_mw.kwargs["allow_credentials"] is False
    finally:
        settings.CORS_ORIGINS = old


@pytest.mark.asyncio
async def test_health_returns_503_when_db_down_and_200_degraded_when_redis_down(
    client: AsyncClient,
) -> None:
    with (
        patch("app.api.routes.health.check_db_health", new=AsyncMock(return_value="unavailable")),
        patch("app.api.routes.health.check_redis_health", new=AsyncMock(return_value="ok")),
    ):
        res_503 = await client.get("/health")
    assert res_503.status_code == 503
    assert res_503.json()["status"] == "unhealthy"

    with (
        patch("app.api.routes.health.check_db_health", new=AsyncMock(return_value="ok")),
        patch("app.api.routes.health.check_redis_health", new=AsyncMock(return_value="unavailable")),
    ):
        res_deg = await client.get("/health")
    assert res_deg.status_code == 200
    assert res_deg.json()["status"] == "degraded"


def test_render_production_yaml_separates_api_and_worker() -> None:
    from pathlib import Path

    import yaml

    prod = yaml.safe_load((Path(__file__).resolve().parent.parent / "render.production.yaml").read_text(encoding="utf-8"))
    types = {s["type"] for s in prod["services"]}
    assert "web" in types and "worker" in types and "keyvalue" in types
    assert prod["databases"][0]["postgresMajorVersion"] == "16"
