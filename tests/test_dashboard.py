import pytest
from httpx import AsyncClient

from tests.support import create_incident

pytestmark = pytest.mark.anyio


async def test_dashboard_renders_metrics_filters_and_local_styles(client: AsyncClient) -> None:
    empty = await client.get("/")
    assert empty.status_code == 200
    assert "No incidents yet" in empty.text
    assert "No matching incidents" in (await client.get("/?q=missing")).text

    incident = await create_incident(client, title="<b>Gateway out</b>", severity="critical")
    another = await create_incident(
        client, title="Queue warning", severity="low", affected_service="queue-worker"
    )
    response = await client.get("/", params={"affected_service": "INVENTORY-API", "q": "Gateway"})
    assert response.status_code == 200
    assert (
        'class="metric-label">Total incidents</div><div class="metric-number">2<' in response.text
    )
    assert (
        'class="metric-label">Critical incidents</div><div class="metric-number">1<'
        in response.text
    )
    assert "Incidents by severity" in response.text
    assert "&lt;b&gt;Gateway out&lt;/b&gt;" in response.text
    assert "<b>Gateway out</b>" not in response.text
    assert "1 incident · Page 1 of 1" in response.text
    table = response.text.split('<table class="table incident-table', 1)[1]
    assert f"Edit incident {incident['id']}" in table
    assert f"Edit incident {another['id']}" not in table
    assert "placeholder=" in response.text
    assert "/static/vendor/bootstrap.min.css" in response.text
    assert (await client.get("/static/app.css")).status_code == 200
    bootstrap = await client.get("/static/vendor/bootstrap.min.css")
    assert bootstrap.status_code == 200
    assert "Bootstrap  v5.3.9" in bootstrap.text or "Bootstrap v5.3.9" in bootstrap.text

    paged = await client.get("/", params={"page_size": 1, "sort_by": "severity"})
    assert "page_size=1&amp;sort_by=severity&amp;page=2#incident-list" in paged.text
    second_page = await client.get("/", params={"page": 2, "page_size": 1, "sort_by": "severity"})
    table = second_page.text.split('<table class="table incident-table', 1)[1]
    assert f"Edit incident {another['id']}" in table
    invalid = await client.get("/?date_from=2025-01-03&date_to=2025-01-02")
    assert invalid.status_code == 422
    assert "Start date must be on or before the end date" in invalid.text


async def test_dashboard_create_edit_resolve_and_reopen(client: AsyncClient) -> None:
    new = await client.get("/incidents/new")
    assert new.status_code == 200
    assert "Create incident" in new.text
    validation = await client.post("/incidents/new", data={"title": "Incomplete incident"})
    assert validation.status_code == 422
    assert "Incomplete incident" in validation.text
    assert "Check the following fields" in validation.text

    fields = {
        "title": "Demo worker timeout",
        "description": "Synthetic worker timed out.",
        "affected_service": "reports",
        "severity": "medium",
        "assigned_engineer": "Demo operator",
    }
    created = await client.post(
        "/incidents/new", data=fields, headers={"origin": "http://testserver"}
    )
    assert created.status_code == 303
    path = created.headers["location"]
    detail = await client.get(path)
    assert detail.status_code == 200
    for text in (
        "Demo worker timeout",
        "Incident timeline",
        "Status history",
        "No status changes recorded.",
    ):
        assert text in detail.text

    edit_form = await client.get(f"{path}/edit")
    assert edit_form.status_code == 200
    assert 'value="Demo operator"' in edit_form.text
    edit = await client.post(
        f"{path}/edit", data=fields | {"severity": "high", "root_cause": "Queue lag."}
    )
    assert edit.status_code == 303
    for status, reason in (
        ("investigating", "Triage started."),
        ("mitigated", "Workload reduced."),
        ("resolved", "Latency recovered."),
        ("open", "Latency regressed."),
    ):
        payload = {"status": status, "status_reason": reason}
        if status == "resolved":
            payload["resolution"] = "Rebalanced synthetic jobs."
        response = await client.post(f"{path}/status", data=payload)
        assert response.status_code == 303
    detail = await client.get(path)
    assert "Rebalanced synthetic jobs." in detail.text
    assert "Latency regressed." in detail.text
    assert "Queue lag." in detail.text
    api_record = (await client.get(f"/api{path}")).json()
    assert api_record["severity"] == "high"
    assert api_record["status"] == "open"
    assert len(api_record["history"]) == 4
    assert api_record["resolved_at"] is None


async def test_browser_errors_and_cross_origin_form_rejection(client: AsyncClient) -> None:
    response = await client.get("/incidents/999")
    assert response.status_code == 404
    assert "Incident unavailable" in response.text
    incident = await create_incident(client)
    path = f"/incidents/{incident['id']}"
    rejected = await client.post(f"{path}/status", data={"status": "investigating"})
    assert rejected.status_code == 422
    assert "Enter a reason for the status change" in rejected.text
    forbidden = await client.post(
        f"{path}/status",
        data={"status": "investigating", "status_reason": "No."},
        headers={"origin": "https://external.example"},
    )
    assert forbidden.status_code == 403
    assert (await client.get(f"/api{path}")).json()["status"] == "open"
