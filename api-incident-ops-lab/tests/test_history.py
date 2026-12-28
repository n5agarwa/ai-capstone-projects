from pathlib import Path

import pytest

from app.core.config import Settings
from app.main import create_app
from app.models.simulation import ProcessingMode
from app.repositories.database import Database
from app.repositories.queue import Queue
from app.schemas.reliability import SimulationConfig, Workload
from app.services.history import Filters, history
from app.services.observations import Observations
from app.services.retry import Outcome
from tests.support import api_client
from tests.test_queue import VirtualClock


def test_nearest_rank_and_backlog_boundaries(database: Database):
    clock = VirtualClock()
    queue = Queue(database, clock)
    obs = Observations(database, clock)
    (run,) = queue.start(Workload(request_count=20), ProcessingMode.NAIVE)
    for duration in reversed(range(20)):
        claim = queue.claim(run)
        clock.advance(1)
        queue.finish(claim, Outcome(200, duration), lambda: 1)
    result = history(obs, Filters())
    (row,) = result.runs
    assert (row.samples, row.p50_ms, row.p95_ms, row.p99_ms) == (20, 9, 18, 19)
    assert [p.backlog for p in result.timeline] == list(range(20, -1, -2))
    assert row.successful == 20 and row.backlog == 0


def test_unfinished_and_expired_claims(database: Database):
    clock = VirtualClock()
    queue = Queue(database, clock)
    obs = Observations(database, clock)
    (run,) = queue.start(Workload(request_count=1), ProcessingMode.RESILIENT)
    assert queue.claim(run)
    report = history(obs, Filters())
    assert report.runs[0].p50_ms is None and report.runs[0].backlog == 1
    assert len(report.timeline) == 1
    clock.advance(120)
    assert queue.recover_expired()
    assert history(obs, Filters()).runs[0].samples == 0


@pytest.mark.anyio
async def test_history_filters_pages_and_restart(tmp_path: Path):
    settings = Settings(database_path=tmp_path / "history.db", recovery_worker=False)
    app = create_app(settings)
    async with api_client(app) as client:
        assert "No matching runs" in (await client.get("/history")).text
        queue = app.state.queue
        workload = Workload(request_count=2, config=SimulationConfig(max_attempts=1))
        (run,) = queue.start(workload, ProcessingMode.RESILIENT)
        for code in (None, 500):
            queue.finish(queue.claim(run), Outcome(code, 0), lambda: 1)
        queue.start(workload, ProcessingMode.NAIVE)
    async with api_client(create_app(settings)) as client:
        url = "/api/v1/history"
        first = (await client.get(url + "?size=1")).json()
        assert first["more_runs"] and first["more_dead"]
        assert first["runs"][0]["mode"] == "naive"
        assert first["dead_letters"][0]["response_status"] == 500
        second = (await client.get(url + "?size=1&page=2&dead_page=2")).json()
        assert second["timeline_run_id"] == run and not second["more_dead"]
        job = second["dead_letters"][0]
        assert job["last_error"] == "timeout" and job["response_status"] is None
        assert second["runs"][0]["p95_ms"] == 0
        assert second["runs"][0]["dead_letter"] == 2
        query = f"?mode=resilient&run_id={run}&error=timeout"
        filtered = (await client.get(url + query)).json()
        assert filtered["dead_letters"] == [job]
        assert (await client.get(url + "?mode=naive")).json()["dead_letters"] == []
        assert (await client.get(url + "?status=running&run_id=" + str(run))).json()["runs"] == []
        page = (await client.get("/history" + query)).text
        assert f"/reliability/requests/{job['id']}" in page and "server_error" not in page
        assert "Older" in (await client.get("/history?mode=&status=&run_id=&size=1")).text
        for invalid in ("page=0", "size=26", "mode=invalid", "dead_page=10001", "run_id=-1"):
            assert (await client.get(url + "?" + invalid)).status_code == 422
