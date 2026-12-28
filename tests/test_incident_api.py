from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.core.config import Settings
from app.main import create_app
from app.models import Incident, IncidentHistory
from tests.support import api_client, create_incident

pytestmark = pytest.mark.anyio


async def test_create_retrieve_update_delete_and_retain_the_audit(
    client: AsyncClient, app: FastAPI
) -> None:
    incident = await create_incident(
        client,
        title="  Inventory API timeouts  ",
        error_category="timeout",
        assigned_engineer="Demo operator",
    )
    incident_id = incident["id"]
    path = f"/api/incidents/{incident_id}"
    assert incident["title"] == "Inventory API timeouts"
    assert incident["status"] == "open"
    assert incident["events"][0]["kind"] == "created"
    assert incident["history"] == []
    assert incident["created_at"].endswith("Z")
    assert incident["updated_at"] == incident["created_at"]
    assert (await client.get(path)).json() == incident
    updated = await client.patch(path, json={"severity": "critical", "assigned_engineer": None})
    assert updated.status_code == 200
    assert updated.json()["severity"] == "critical"
    assert updated.json()["assigned_engineer"] is None
    assert updated.json()["created_at"] == incident["created_at"]
    assert updated.json()["updated_at"] >= incident["updated_at"]
    assert updated.json()["history"] == []
    await client.patch(path, json={"status": "investigating", "status_reason": "Started triage."})

    deleted = await client.delete(path)
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert (await client.get(path)).json()["error"]["code"] == "incident_not_found"
    assert (await client.patch(path, json={"severity": "low"})).status_code == 404
    assert (await client.delete(path)).status_code == 404
    assert (await client.get("/api/incidents")).json()["total"] == 0
    with app.state.database.transaction() as session:
        assert session.get_one(Incident, incident_id).deleted_at is not None
        assert session.scalars(select(IncidentHistory)).one().reason == "Started triage."


async def test_lifecycle_resolution_and_reopening(client: AsyncClient) -> None:
    incident = await create_incident(client)
    path = f"/api/incidents/{incident['id']}"
    invalid = await client.patch(path, json={"status": "resolved", "severity": "low"})
    assert invalid.status_code == 409
    assert invalid.json()["error"]["code"] == "invalid_transition"
    assert (await client.get(path)).json() == incident

    no_reason = await client.patch(path, json={"status": "investigating"})
    assert no_reason.status_code == 422
    assert no_reason.json()["error"]["fields"][0]["field"] == "status_reason"
    for status in ("investigating", "mitigated"):
        response = await client.patch(
            path, json={"status": status, "status_reason": f"Now {status}."}
        )
        assert response.status_code == 200
        assert response.json()["status"] == status
        assert response.json()["resolved_at"] is None

    incomplete = await client.patch(path, json={"status": "resolved", "status_reason": "Healthy."})
    assert incomplete.status_code == 422
    assert incomplete.json()["error"]["code"] == "missing_resolution"
    resolved = await client.patch(
        path,
        json={
            "status": "resolved",
            "status_reason": "Stable after observation.",
            "resolution": "Increased the test timeout.",
            "root_cause": "Synthetic deadline mismatch.",
        },
    )
    assert resolved.status_code == 200
    assert resolved.json()["resolved_at"].endswith("Z")
    assert (await client.patch(path, json={"resolution": None})).status_code == 422

    reopened = await client.patch(
        path, json={"status": "open", "status_reason": "Timeout recurred."}
    )
    assert reopened.status_code == 200
    record = reopened.json()
    assert record["status"] == "open"
    assert record["resolved_at"] is None
    assert record["resolution"] == "Increased the test timeout."
    assert [(entry["previous_status"], entry["new_status"]) for entry in record["history"]] == [
        ("open", "investigating"),
        ("investigating", "mitigated"),
        ("mitigated", "resolved"),
        ("resolved", "open"),
    ]
    assert record["history"][-1]["reason"] == "Timeout recurred."
    assert all(
        entry["incident_id"] == incident["id"] and entry["created_at"].endswith("Z")
        for entry in record["history"]
    )
    same_status = await client.patch(path, json={"status": "open", "status_reason": "Duplicate."})
    assert same_status.json() == record


async def test_search_filters_utc_bounds_pagination_and_sorting(
    client: AsyncClient, app: FastAPI
) -> None:
    first = await create_incident(client, title="Throttle 50% response", severity="critical")
    second = await create_incident(client, title="Inventory delayed", severity="medium")
    third = await create_incident(
        client, title="Gateway offline", severity="high", affected_service="gateway"
    )
    with app.state.database.transaction(write=True) as session:
        session.get_one(Incident, first["id"]).created_at = datetime(2025, 5, 4, tzinfo=UTC)
        session.get_one(Incident, second["id"]).created_at = datetime(
            2025, 5, 4, 23, 59, 59, 999999, UTC
        )
        session.get_one(Incident, third["id"]).created_at = datetime(2025, 5, 5, tzinfo=UTC)
    await client.patch(
        f"/api/incidents/{first['id']}",
        json={
            "status": "investigating",
            "status_reason": "Checking thresholds.",
        },
    )

    combined = await client.get(
        "/api/incidents",
        params={
            "q": "THROTTLE 50%",
            "status": "investigating",
            "severity": "critical",
            "affected_service": "INVENTORY-API",
            "date_from": "2025-05-04",
            "date_to": "2025-05-04",
        },
    )
    assert combined.status_code == 200
    assert [row["id"] for row in combined.json()["items"]] == [first["id"]]
    literal = await client.get("/api/incidents", params={"q": "%"})
    assert [row["id"] for row in literal.json()["items"]] == [first["id"]]
    day = await client.get(
        "/api/incidents", params={"date_from": "2025-05-04", "date_to": "2025-05-04"}
    )
    assert [row["id"] for row in day.json()["items"]] == [second["id"], first["id"]]
    sort_params = {"sort_by": "severity", "sort_order": "asc", "page_size": 1}
    for page, expected in enumerate((second, third, first), start=1):
        response = await client.get("/api/incidents", params=sort_params | {"page": page})
        assert response.json()["total"] == 3
        assert response.json()["page"] == page
        assert response.json()["items"][0]["id"] == expected["id"]


async def test_invalid_inputs_and_openapi_contract(client: AsyncClient) -> None:
    for url in (
        "/api/incidents?page=0",
        "/api/incidents?page_size=101",
        "/api/incidents?status=broken",
        "/api/incidents?sort_by=unknown",
        "/api/incidents?date_from=2025-01-03&date_to=2025-01-02",
        "/api/incidents/0",
        "/api/incidents/9223372036854775808",
    ):
        response = await client.get(url)
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_error"
    invalid = await client.post("/api/incidents", json={"title": "   ", "severity": "missing"})
    assert invalid.status_code == 422
    assert {field["field"] for field in invalid.json()["error"]["fields"]} == {
        "title",
        "description",
        "severity",
        "affected_service",
    }
    malformed = await client.post(
        "/api/incidents", content="{", headers={"content-type": "application/json"}
    )
    assert malformed.status_code == 422
    assert malformed.json()["error"]["code"] == "validation_error"
    incident = await create_incident(client)
    assert (
        await client.patch(f"/api/incidents/{incident['id']}", json={"title": None})
    ).status_code == 422
    response = await client.put(f"/api/incidents/{incident['id']}")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"
    assert (await client.get("/api/unknown")).json()["error"]["code"] == "not_found"

    schema = (await client.get("/openapi.json")).json()
    assert set(schema["paths"]["/api/incidents"]) == {"get", "post"}
    assert set(schema["paths"]["/api/incidents/{incident_id}"]) == {"get", "patch", "delete"}
    page_size = next(
        p
        for p in schema["paths"]["/api/incidents"]["get"]["parameters"]
        if p["name"] == "page_size"
    )
    assert page_size["schema"]["maximum"] == 100
    assert "409" in schema["paths"]["/api/incidents/{incident_id}"]["patch"]["responses"]


async def test_storage_survives_restart_and_location_is_retrievable(tmp_path: Path) -> None:
    settings = Settings(database_path=tmp_path / "persistent.sqlite3")
    async with api_client(create_app(settings)) as client:
        response = await client.post(
            "/api/incidents",
            json={
                "title": "Synthetic timeout",
                "description": "Deadline exceeded.",
                "severity": "high",
                "affected_service": "reports-api",
            },
        )
        assert response.status_code == 201
        path = response.headers["location"]
        assert path == f"/api/incidents/{response.json()['id']}"
    async with api_client(create_app(settings)) as client:
        assert (await client.get(path)).json() == response.json()


async def test_history_failure_rolls_back_incident_changes(
    client: AsyncClient, app: FastAPI
) -> None:
    incident = await create_incident(client)
    path = f"/api/incidents/{incident['id']}"
    with app.state.database.engine.begin() as connection:
        connection.exec_driver_sql("""
            CREATE TRIGGER reject_history BEFORE INSERT ON incident_history
            BEGIN SELECT RAISE(ABORT, 'synthetic history write failure'); END
        """)

    rejected = await client.patch(
        path,
        json={
            "status": "investigating",
            "status_reason": "Started triage.",
            "severity": "critical",
        },
    )
    assert rejected.status_code == 500
    assert rejected.json()["error"]["code"] == "storage_error"
    assert "synthetic" not in rejected.text
    assert (await client.get(path)).json() == incident


async def test_concurrent_submissions_record_one_status_change(client: AsyncClient) -> None:
    incident = await create_incident(client)
    path = f"/api/incidents/{incident['id']}"
    reasons = {"First operator started triage.", "Second operator started triage."}

    async def start_triage(reason: str) -> None:
        response = await client.patch(
            path, json={"status": "investigating", "status_reason": reason}
        )
        assert response.status_code == 200

    async with anyio.create_task_group() as tasks:
        for reason in reasons:
            tasks.start_soon(start_triage, reason)

    history = (await client.get(path)).json()["history"]
    assert len(history) == 1
    assert history[0]["reason"] in reasons
