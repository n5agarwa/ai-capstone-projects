from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from app.models import ApiRequest, RequestAttempt
from app.models.simulation import JobState, ProcessingMode
from app.repositories.database import Database
from app.repositories.queue import Queue, QueueProblem
from app.schemas.reliability import SimulationConfig, Submission, Workload
from app.services.retry import Outcome, backoff, retry_after
from tests.test_mock_api import submission


class VirtualClock:
    def __init__(self) -> None:
        self.seconds = 0.0
        self.start = datetime(2025, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return self.seconds

    def now(self) -> datetime:
        return self.start + timedelta(seconds=self.seconds)

    def advance(self, seconds: float) -> None:
        self.seconds += seconds

    async def sleep(self, seconds: float) -> None:
        import asyncio

        target = self.seconds + seconds
        while self.seconds < target:
            await asyncio.sleep(0)


def test_queue_identity_backpressure_and_atomic_claim(database: Database) -> None:
    clock = VirtualClock()
    queue = Queue(database, clock)
    (run,) = queue.start(
        Workload(request_count=0, config=SimulationConfig(queue_limit=1)), ProcessingMode.RESILIENT
    )
    body = Submission.model_validate(submission())
    job, reused = queue.submit(run, body)
    assert not reused
    assert queue.submit(run, body) == (job, True)
    with pytest.raises(QueueProblem, match="another job"):
        queue.submit(run, body.model_copy(update={"customer_id": "demo-777"}))
    with pytest.raises(QueueProblem, match="configured limit"):
        queue.submit(run, Submission.model_validate(submission(2)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(queue.claim, [run, run]))
    winners = [claim for claim in claims if claim is not None]
    assert len(winners) == 1 and winners[0].id == job
    assert queue.finish(winners[0], Outcome(200, 7), lambda: 1).state == JobState.COMPLETED


def test_interrupted_worker_lease_is_recovered_after_reconnect(database: Database) -> None:
    clock = VirtualClock()
    queue = Queue(database, clock)
    (run,) = queue.start(Workload(request_count=2), ProcessingMode.RESILIENT)
    first = queue.claim(run)
    assert first is not None
    database.dispose()
    database.initialize()
    resumed = Queue(database, clock)
    assert resumed.recover_expired() == []
    clock.advance(6)
    (recovered,) = resumed.recover_expired()
    assert recovered.state == JobState.RETRY_SCHEDULED
    assert resumed.finish(first, Outcome(200, 6), lambda: 1) is None
    pending = resumed.claim(run)
    assert pending is not None and pending.id != first.id
    retry = resumed.claim(run)
    assert retry is not None and retry.id == first.id and retry.attempt == 2
    assert resumed.finish(retry, Outcome(200, 3), lambda: 1).state == JobState.COMPLETED
    with database.transaction() as session:
        assert session.get_one(ApiRequest, first.id).attempts[0].error_code == "lease_expired"
        assert session.get_one(ApiRequest, pending.id).state == JobState.PROCESSING


def test_retry_jitter_and_retry_after() -> None:
    config = SimulationConfig(base_delay_seconds=2, max_delay_seconds=5)
    assert [backoff(n, config, jitter=lambda: 1) for n in (1, 2, 3, 4)] == [2, 4, 5, 5]
    assert backoff(3, config, jitter=lambda: 0) == 2.5
    assert backoff(3, config, 10, lambda: 0) == 10
    now = datetime(2025, 1, 1, tzinfo=UTC)
    assert retry_after("7", now) == 7
    assert retry_after("Wed, 01 Jan 2025 00:00:05 GMT", now) == 5
    assert retry_after("invalid", now) is None


def test_retry_limits_permanent_failure_and_cooldown(database: Database) -> None:
    clock = VirtualClock()
    queue = Queue(database, clock)
    (run,) = queue.start(
        Workload(request_count=2, config=SimulationConfig(max_attempts=2)), ProcessingMode.RESILIENT
    )
    first = queue.claim(run)
    assert first is not None
    limited = queue.finish(first, Outcome(429, 1, retry_after=3), lambda: 0)
    assert limited.state == JobState.RATE_LIMITED and limited.retry_delay_ms == 3000
    assert queue.claim(run) is None
    clock.advance(3)
    second = queue.claim(run)
    assert second.id != first.id
    assert queue.finish(second, Outcome(401, 2), lambda: 0).state == JobState.FAILED
    again = queue.claim(run)
    assert again.id == first.id and again.attempt == 2
    assert queue.finish(again, Outcome(500, 2), lambda: 1).state == JobState.DEAD_LETTER
    with database.transaction() as session:
        assert session.query(RequestAttempt).count() == 3
