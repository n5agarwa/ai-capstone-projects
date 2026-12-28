from pathlib import Path

import pytest
from sqlalchemy import inspect

from app.core.config import Settings
from app.main import create_app
from app.models import RequestAttempt
from tests.support import api_client

pytestmark = pytest.mark.anyio


async def test_service_creates_database_and_exposes_health_responses(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "incident.sqlite3"
    app = create_app(Settings(database_path=path))
    assert not path.exists()

    async with api_client(app) as client:
        assert path.is_file()
        database = app.state.database
        assert set(inspect(database.engine).get_table_names()) == {
            "incidents",
            "incident_events",
            "incident_history",
            "mock_receipts",
            "processing_control",
            "recovery_alerts",
            "simulation_runs",
            "api_requests",
            "request_attempts",
        }
        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        readiness = await client.get("/ready")
        assert readiness.status_code == 200
        assert readiness.json() == {"status": "ready"}


async def test_readiness_reports_unavailable_if_schema_becomes_incomplete(tmp_path: Path) -> None:
    app = create_app(Settings(database_path=tmp_path / "incident.sqlite3"))
    async with api_client(app) as client:
        RequestAttempt.__table__.drop(app.state.database.engine)
        response = await client.get("/ready")
        assert response.status_code == 503
        assert response.json() == {"status": "unavailable"}
        assert (await client.get("/health")).status_code == 200


async def test_openapi_and_invalid_routes(tmp_path: Path) -> None:
    app = create_app(Settings(database_path=tmp_path / "incident.sqlite3"))
    async with api_client(app) as client:
        response = await client.get("/openapi.json")
        assert response.status_code == 200
        paths = response.json()["paths"]
        assert {"/health", "/ready"} <= paths.keys()
        assert {"200", "503"} <= paths["/ready"]["get"]["responses"].keys()
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/redoc")).status_code == 404
        assert (await client.post("/health")).status_code == 405
        assert (await client.get("/missing")).status_code == 404


async def test_app_uses_database_path_from_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "redirected.sqlite3"
    monkeypatch.setenv("INCIDENT_DATABASE_PATH", str(path))

    async with api_client(create_app()) as client:
        assert (await client.get("/ready")).status_code == 200
        assert path.is_file()
