import asyncio
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select

from app.core.config import Settings
from app.main import create_app
from app.models import MockReceipt, SimulationRun
from app.models.simulation import CircuitState, ProcessingMode
from app.repositories.database import Database
from app.repositories.queue import Queue
from app.schemas.reliability import ProcessingConfig, SimulationConfig, Workload
from app.services.alerts import AlertMonitor
from app.services.observations import Observations
from app.services.retry import Outcome
from app.services.worker import RecoveryWorker
from tests.support import api_client
from tests.test_mock_api import submission
from tests.test_queue import VirtualClock


def test_circuit_ignores_throttling_and_allows_one_recovery_probe(database: Database) -> None:
    clock = VirtualClock()
    queue = Queue(database, clock)
    config = SimulationConfig(
        circuit_threshold=1, circuit_cooldown_seconds=2, circuit_alert_seconds=1
    )
    (run,) = queue.start(Workload(request_count=4, config=config), ProcessingMode.RESILIENT)
    first = queue.claim(run)
    assert first is not None
    assert queue.finish(first, Outcome(429, 1, 2), lambda: 1).circuit == CircuitState.CLOSED
    clock.advance(2)
    lost = queue.claim(run)
    assert lost is not None
    assert queue.finish(lost, Outcome(503, 1), lambda: 1).circuit == CircuitState.OPEN
    assert queue.claim(run) is None
    clock.advance(1)
    monitor = AlertMonitor(database, clock)
    monitor.refresh()
    monitor.refresh()
    alerts = Observations(database, clock).run(run).incidents
    assert sum(alert.condition == "circuit_open" for alert in alerts) == 1
    clock.advance(1)
    probe = queue.claim(run)
    assert probe is not None and probe.circuit == CircuitState.HALF_OPEN
    assert queue.claim(run) is None
    assert queue.finish(probe, Outcome(503, 1), lambda: 1).circuit == CircuitState.OPEN
    clock.advance(2)
    probe = queue.claim(run)
    assert probe is not None and probe.circuit == CircuitState.HALF_OPEN
    assert queue.finish(probe, Outcome(200, 1), lambda: 1).circuit == CircuitState.CLOSED
    assert queue.claim(run) is not None


def test_error_rate_alert_and_opt_in_resolution(database: Database) -> None:
    clock = VirtualClock()
    queue = Queue(database, clock)
    config = SimulationConfig(error_alert_min_samples=2, error_window_seconds=2, auto_resolve=True)
    (run,) = queue.start(Workload(request_count=2, config=config), ProcessingMode.RESILIENT)
    for _ in range(2):
        claim = queue.claim(run)
        assert claim is not None
        queue.finish(claim, Outcome(500, 1), lambda: 1)
    monitor = AlertMonitor(database, clock)
    monitor.refresh()
    (alert,) = Observations(database, clock).run(run).incidents
    assert alert.condition == "error_rate" and alert.status == "investigating"
    clock.advance(1)
    for _ in range(2):
        claim = queue.claim(run)
        assert claim is not None
        queue.finish(claim, Outcome(200, 1), lambda: 1)
    clock.advance(1.5)
    monitor.refresh()
    (recovered,) = Observations(database, clock).run(run).incidents
    assert recovered.incident_id == alert.incident_id
    assert recovered.status == "resolved" and recovered.recovered_at is not None


def test_throttling_alert_requires_observed_duration(database: Database) -> None:
    clock = VirtualClock()
    queue = Queue(database, clock)
    (run,) = queue.start(
        Workload(request_count=2, config=SimulationConfig(throttle_alert_seconds=2)),
        ProcessingMode.RESILIENT,
    )
    initial = queue.claim(run)
    assert initial is not None
    queue.finish(initial, Outcome(429, 1, 1), lambda: 1)
    clock.advance(3)
    monitor = AlertMonitor(database, clock)
    monitor.refresh()
    observations = Observations(database, clock)
    assert observations.run(run).incidents == []
    later = queue.claim(run)
    assert later is not None
    queue.finish(later, Outcome(429, 1, 1), lambda: 1)
    monitor.refresh()
    assert [alert.condition for alert in observations.run(run).incidents] == ["rate_limited"]


@pytest.mark.anyio
async def test_worker_respects_global_rate_and_concurrency_and_pause(database: Database) -> None:
    clock = VirtualClock()
    queue = Queue(database, clock)
    workload = Workload(request_count=4)
    queue.start(workload, ProcessingMode.RESILIENT)
    queue.start(workload, ProcessingMode.RESILIENT)
    gate = asyncio.Event()
    reached = asyncio.Event()
    starts = []
    active = peak = 0

    async def upstream(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        starts.append(request.headers["x-simulation-run"])
        if active == 2:
            reached.set()
        await gate.wait()
        active -= 1
        return httpx.Response(200)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(upstream), base_url="http://sim"
    ) as client:
        worker = RecoveryWorker(queue, client, clock)
        queue.config(ProcessingConfig(enabled=False, concurrency=2, outbound_capacity=3))
        await worker.tick()
        assert starts == []
        queue.update_config({"enabled": "true"})
        await worker.tick()
        await asyncio.wait_for(reached.wait(), timeout=2)
        assert len(set(starts)) == 2
        assert peak == 2
        gate.set()
        await worker.drain()
        await worker.tick()
        await worker.drain()
        await worker.tick()
        await worker.drain()
        assert len(starts) == 3
        clock.advance(1)
        await worker.tick()
        await worker.drain()
        assert 4 <= len(starts) <= 6


@pytest.mark.anyio
async def test_downstream_commit_survives_a_client_timeout(tmp_path: Path) -> None:
    clock = VirtualClock()
    app = create_app(
        Settings(database_path=tmp_path / "timeout.sqlite3", recovery_worker=False),
        clock=clock,
        jitter=lambda: 1,
    )
    async with api_client(app) as client:
        launched = await client.post(
            "/api/v1/simulations",
            json={
                "request_count": 0,
                "config": {
                    "fault": "committed_timeout",
                    "fault_every": 1,
                    "latency_ms": 0,
                    "timeout_ms": 100,
                },
            },
        )
        run = launched.json()["run_id"]
        body = submission()
        result = await client.post(f"/api/v1/simulations/{run}/requests", json=body)
        assert result.status_code == 202
        job = result.json()["job_id"]
        repeated = await client.post(f"/api/v1/simulations/{run}/requests", json=body)
        assert repeated.status_code == 200 and repeated.json() == {"job_id": job, "replayed": True}
        worker = app.state.recovery_worker
        await worker.tick()

        def committed() -> bool:
            with app.state.database.transaction() as session:
                return session.scalar(select(func.count()).select_from(MockReceipt)) == 1

        async with asyncio.timeout(3):
            while not await asyncio.to_thread(committed):
                await asyncio.sleep(0)
        clock.advance(0.11)
        await asyncio.wait_for(worker.drain(), timeout=3)
        first = (await client.get(f"/api/v1/requests/{job}")).json()
        assert first["state"] == "retry_scheduled"
        assert first["attempts"][0]["error_code"] == "timeout"
        clock.advance(1)
        await worker.tick()
        await worker.drain()
        final = (await client.get(f"/api/v1/requests/{job}")).json()
        assert final["state"] == "completed" and final["attempts"][1]["replayed"]
        metrics = (await client.get(f"/api/v1/metrics?run_id={run}")).json()
        assert metrics["downstream_operations"] == metrics["downstream_replays"] == 1
        assert metrics["duplicate_operations"] == 0
        report = (await client.get(f"/api/v1/history?run_id={run}")).json()
        assert report["runs"][0]["samples"] == 2
        assert report["runs"][0]["successful"] == 1


@pytest.mark.anyio
async def test_full_virtual_workload_metrics_and_automated_incidents(tmp_path: Path) -> None:
    clock = VirtualClock()
    app = create_app(
        Settings(database_path=tmp_path / "comparison.sqlite3", recovery_worker=False),
        clock=clock,
        jitter=lambda: 1,
    )
    async with api_client(app) as client:
        assert (await client.get("/reliability")).status_code == 200
        await client.put("/api/v1/processing", json={"concurrency": 8, "outbound_capacity": 36})
        launched = await client.post(
            "/api/v1/comparisons",
            json={
                "request_count": 100,
                "config": {
                    "capacity": 20,
                    "window_seconds": 2,
                    "latency_ms": 0,
                    "max_attempts": 12,
                },
            },
        )
        assert launched.status_code == 202, launched.text
        run_ids = launched.json()["run_ids"]
        comparison = f"/api/v1/comparisons/{launched.json()['comparison_id']}"
        reliable = run_ids[-1]
        worker = app.state.recovery_worker
        for _ in range(180):
            await worker.tick()
            await worker.drain()
            clock.advance(0.25)
            rows = (await client.get(comparison)).json()
            if all(row["status"] == "completed" for row in rows):
                break
        clock.advance(2)
        await worker.tick()
        naive, recovered = (await client.get(comparison)).json()
        before, after = naive["metrics"], recovered["metrics"]
        assert before["submitted"] == after["submitted"] == 100
        assert before["successful"] < after["successful"] == 100
        assert before["failed"] == before["throttled_jobs"] > 0
        assert before["retries"] == 0 and after["retries"] > 0 and after["rate_limited"] > 0
        assert after["queued"] == after["dead_letter"] == after["active_workers"] == 0
        assert after["downstream_operations"] == 100 and after["duplicate_operations"] == 0
        assert after["recovery_seconds"] > 0
        assert {alert["condition"] for alert in recovered["incidents"]} == {
            "backlog",
            "rate_limited",
        }
        assert all(alert["status"] == "mitigated" for alert in recovered["incidents"])
        for alert in recovered["incidents"]:
            detail = (await client.get(f"/api/incidents/{alert['incident_id']}")).json()
            assert [item["new_status"] for item in detail["history"]] == [
                "investigating",
                "mitigated",
            ]
            assert any(item["kind"] == "recovery_finished" for item in detail["events"])
        dashboard = await client.get(f"/reliability?run_id={reliable}")
        assert dashboard.status_code == 200
        assert "Workload comparison" in dashboard.text and "Downstream ops" in dashboard.text
        jobs = (await client.get(f"/api/v1/simulations/{reliable}/requests?limit=100")).json()
        assert len(jobs) == 100 and all(job["state"] == "completed" for job in jobs)
        job_page = await client.get(f"/reliability/requests/{jobs[0]['id']}")
        assert job_page.status_code == 200 and jobs[0]["correlation_id"] in job_page.text


@pytest.mark.anyio
async def test_reset_requires_confirmation_and_safe_pause(tmp_path: Path) -> None:
    app = create_app(Settings(database_path=tmp_path / "reset.sqlite3", recovery_worker=False))
    async with api_client(app) as client:
        manual = (
            await client.post(
                "/api/incidents",
                json={
                    "title": "Manual note",
                    "description": "Keep this incident.",
                    "severity": "low",
                    "affected_service": "lab",
                },
            )
        ).json()
        run = (await client.post("/api/v1/simulations", json={"request_count": 2})).json()["run_id"]
        assert (await client.post("/api/v1/simulations/reset", json={})).status_code == 422
        assert (
            await client.post("/api/v1/simulations/reset", json={"confirmation": "RESET"})
        ).status_code == 409
        await client.put("/api/v1/processing", json={"enabled": False})
        assert (
            await client.post("/reliability/reset", data={"confirmation": "yes"})
        ).status_code == 422
        result = await client.post("/api/v1/simulations/reset", json={"confirmation": "RESET"})
        assert result.json() == {"removed_runs": 1}
        assert (await client.get("/api/v1/history")).json()["runs"] == []
        assert (await client.get(f"/api/v1/simulations/{run}")).status_code == 404
        assert (await client.get(f"/api/incidents/{manual['id']}")).status_code == 200
        with app.state.database.transaction() as session:
            assert session.get(SimulationRun, run) is None
