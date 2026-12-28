from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient


@asynccontextmanager
async def api_client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=transport, base_url="http://testserver") as client,
    ):
        yield client


async def create_incident(client: AsyncClient, **overrides: str) -> dict:
    data = {
        "title": "Inventory API is timing out",
        "description": "The synthetic inventory feed missed its response deadline.",
        "severity": "high",
        "affected_service": "inventory-api",
    }
    response = await client.post("/api/incidents", json=data | overrides)
    assert response.status_code == 201, response.text
    return response.json()
