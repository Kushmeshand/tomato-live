from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_health_endpoint(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["service"] == "Tomato Live API"
    assert "database" in body
    assert "redis" in body
    assert body["redis"] == "disabled"


@pytest.mark.asyncio
async def test_openapi_docs_enabled(client: AsyncClient) -> None:
    docs_res = await client.get("/docs")
    assert docs_res.status_code == 200
    openapi_res = await client.get("/openapi.json")
    assert openapi_res.status_code == 200
    schema = openapi_res.json()
    assert "/api/orders" in schema["paths"]
    assert "/api/orders/{order_id}" in schema["paths"]
    assert "/api/orders/{order_id}/status" in schema["paths"]
    assert "/health" in schema["paths"]
