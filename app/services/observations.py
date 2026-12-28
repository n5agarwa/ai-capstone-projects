from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, selectinload

from app.core.clock import Clock
from app.models import (
    ApiRequest,
    Incident,
    MockReceipt,
    RecoveryAlert,
    RequestAttempt,
    SimulationRun,
)
from app.models.incident import IncidentStatus
from app.models.simulation import CircuitState, JobState, ProcessingMode, RunStatus
from app.repositories.database import Database
from app.repositories.queue import WAITING, QueueProblem, require_run
from app.schemas.reliability import SimulationConfig


@dataclass(frozen=True)
class RunMetrics:
    submitted: int
    successful: int
    failed: int
    rate_limited: int
    throttled_jobs: int
    server_errors: int
    queued: int
    active_workers: int
    retries: int
    dead_letter: int
    average_latency_ms: float | None
    throughput: float | None
    elapsed_seconds: float | None
    recovery_seconds: float | None
    downstream_operations: int
    duplicate_operations: int
    downstream_replays: int


@dataclass(frozen=True)
class AlertView:
    incident_id: int
    condition: str
    status: IncidentStatus
    detected_at: datetime
    recovered_at: datetime | None


@dataclass(frozen=True)
class RunView:
    id: int
    mode: ProcessingMode
    status: RunStatus
    comparison_id: str | None
    config: SimulationConfig
    created_at: datetime
    completed_at: datetime | None
    cooldown_until: datetime | None
    circuit_state: CircuitState
    circuit_until: datetime | None
    metrics: RunMetrics
    incidents: list[AlertView]
    active_incidents: int


def measure(session: Session, run: SimulationRun, now: datetime) -> RunMetrics:
    counts = dict(
        session.execute(
            select(ApiRequest.state, func.count())
            .where(ApiRequest.run_id == run.id)
            .group_by(ApiRequest.state)
        ).all()
    )
    attempts = session.execute(
        select(
            func.count().filter(RequestAttempt.http_status == 429),
            func.count(
                func.distinct(case((RequestAttempt.http_status == 429, RequestAttempt.request_id)))
            ),
            func.count().filter(RequestAttempt.http_status.in_((500, 503))),
            func.count().filter(RequestAttempt.number > 1),
            func.avg(RequestAttempt.duration_ms).filter(
                RequestAttempt.finished_at.is_not(None),
                RequestAttempt.error_code.is_distinct_from("lease_expired"),
            ),
            func.count().filter(RequestAttempt.replayed.is_(True)),
            func.max(RequestAttempt.finished_at).filter(RequestAttempt.http_status == 200),
        )
        .select_from(RequestAttempt)
        .join(ApiRequest)
        .where(ApiRequest.run_id == run.id)
    ).one()
    throttled, throttled_jobs, server_errors, retries, latency, replays, last_success = attempts
    receipts, logical = session.execute(
        select(func.count(), func.count(func.distinct(MockReceipt.request_uid))).where(
            MockReceipt.scope == str(run.id)
        )
    ).one()
    successful = counts.get(JobState.COMPLETED, 0)
    elapsed = (
        max(0.0, ((run.completed_at or now) - run.created_at).total_seconds())
        if run.started_at
        else None
    )
    recovery = None
    if (
        run.completed_at
        and run.first_throttled_at
        and run.mode == ProcessingMode.RESILIENT
        and last_success
        and last_success >= run.last_throttled_at
    ):
        recovery = (run.completed_at - run.first_throttled_at).total_seconds()
    return RunMetrics(
        submitted=sum(counts.values()),
        successful=successful,
        failed=counts.get(JobState.FAILED, 0) + counts.get(JobState.DEAD_LETTER, 0),
        rate_limited=throttled,
        throttled_jobs=throttled_jobs,
        server_errors=server_errors,
        queued=sum(counts.get(state, 0) for state in WAITING),
        active_workers=counts.get(JobState.PROCESSING, 0),
        retries=retries,
        dead_letter=counts.get(JobState.DEAD_LETTER, 0),
        average_latency_ms=latency,
        throughput=successful / elapsed if elapsed else None,
        elapsed_seconds=elapsed,
        recovery_seconds=recovery,
        downstream_operations=receipts,
        duplicate_operations=receipts - logical,
        downstream_replays=replays,
    )


def run_view(session: Session, run: SimulationRun, now: datetime) -> RunView:
    rows = session.execute(
        select(RecoveryAlert, Incident.status)
        .join(Incident)
        .where(RecoveryAlert.run_id == run.id, Incident.deleted_at.is_(None))
        .order_by(RecoveryAlert.id)
    )
    incidents = [
        AlertView(alert.incident_id, alert.condition, status, alert.detected_at, alert.recovered_at)
        for alert, status in rows
    ]
    return RunView(
        run.id,
        run.mode,
        run.status,
        run.comparison_id,
        SimulationConfig.model_validate(run.configuration),
        run.created_at,
        run.completed_at,
        run.cooldown_until,
        run.circuit_state,
        run.circuit_until,
        measure(session, run, now),
        incidents,
        sum(
            alert.status in {IncidentStatus.OPEN, IncidentStatus.INVESTIGATING}
            for alert in incidents
        ),
    )


class Observations:
    def __init__(self, database: Database, clock: Clock) -> None:
        self.database = database
        self.clock = clock

    def run(self, run_id: int) -> RunView:
        with self.database.transaction() as session:
            return run_view(session, require_run(session, run_id), self.clock.now())

    def comparisons(self, comparison_id: str) -> list[RunView]:
        with self.database.transaction() as session:
            runs = list(
                session.scalars(
                    select(SimulationRun)
                    .where(
                        SimulationRun.comparison_id == comparison_id,
                        SimulationRun.managed.is_(True),
                    )
                    .order_by(SimulationRun.id)
                )
            )
            if not runs:
                raise QueueProblem(
                    404, "comparison_not_found", "Workload comparison was not found."
                )
            return [run_view(session, run, self.clock.now()) for run in runs]

    def runs(self) -> list[SimulationRun]:
        with self.database.transaction() as session:
            return list(
                session.scalars(
                    select(SimulationRun)
                    .where(SimulationRun.managed.is_(True))
                    .order_by(SimulationRun.id.desc())
                    .limit(30)
                )
            )

    def jobs(self, run_id: int, offset: int = 0, limit: int = 50) -> list[ApiRequest]:
        with self.database.transaction() as session:
            require_run(session, run_id)
            return list(
                session.scalars(
                    select(ApiRequest)
                    .where(ApiRequest.run_id == run_id)
                    .order_by(ApiRequest.id)
                    .offset(offset)
                    .limit(limit)
                )
            )

    def job(self, job_id: int) -> ApiRequest:
        with self.database.transaction() as session:
            job = session.scalar(
                select(ApiRequest)
                .join(SimulationRun)
                .where(ApiRequest.id == job_id, SimulationRun.managed.is_(True))
                .options(selectinload(ApiRequest.attempts))
            )
            if job is None:
                raise QueueProblem(404, "job_not_found", "Request was not found.")
            return job
