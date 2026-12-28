from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.models import (
    ApiRequest,
    Incident,
    MockReceipt,
    ProcessingControl,
    RecoveryAlert,
    RequestAttempt,
    SimulationRun,
)
from app.models.simulation import CircuitState, JobState, ProcessingMode, RequestStatus, RunStatus
from app.repositories.database import Database
from app.schemas.reliability import (
    Operation,
    ProcessingConfig,
    SimulationConfig,
    Submission,
    Workload,
)
from app.services.circuit import permits_claim, record_outcome
from app.services.retry import Outcome, backoff

WAITING = (JobState.PENDING, JobState.RATE_LIMITED, JobState.RETRY_SCHEDULED)
UNFINISHED = (*WAITING, JobState.PROCESSING)
ACTIVE_RUNS = (RunStatus.PENDING, RunStatus.RUNNING)
MAX_ACTIVE_RUNS = 8


class QueueProblem(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Claim:
    id: int
    run_id: int
    token: str
    attempt: int
    correlation_id: str
    mode: ProcessingMode
    config: SimulationConfig
    body: Submission
    previous: JobState
    circuit: CircuitState


@dataclass(frozen=True)
class Transition:
    request_id: int
    run_id: int
    correlation_id: str
    attempt: int
    state: JobState
    circuit: CircuitState
    retry_delay_ms: int | None


def require_run(session: Session, run_id: int) -> SimulationRun:
    run = session.get(SimulationRun, run_id)
    if run is None or not run.managed:
        raise QueueProblem(404, "run_not_found", "Simulation run was not found.")
    return run


def control(session: Session) -> ProcessingConfig:
    row = session.get(ProcessingControl, 1)
    return ProcessingConfig.model_validate(row) if row is not None else ProcessingConfig()


def set_state(job: ApiRequest, state: JobState) -> None:
    job.state = state
    if state in WAITING:
        job.status = RequestStatus.QUEUED
    elif state == JobState.COMPLETED:
        job.status = RequestStatus.SUCCEEDED
    else:
        job.status = RequestStatus.FAILED


def close_run(session: Session, run: SimulationRun, now: datetime) -> None:
    if (
        session.scalar(
            select(ApiRequest.id)
            .where(ApiRequest.run_id == run.id, ApiRequest.state.in_(UNFINISHED))
            .limit(1)
        )
        is None
    ):
        run.status = RunStatus.COMPLETED
        run.completed_at = now


class Queue:
    def __init__(self, database: Database, clock: Clock) -> None:
        self.database = database
        self.clock = clock

    def config(self, value: ProcessingConfig | None = None) -> ProcessingConfig:
        with self.database.transaction(write=value is not None) as session:
            if value is None:
                return control(session)
            session.merge(ProcessingControl(id=1, **value.model_dump()))
            return value

    def update_config(self, changes: dict[str, str]) -> ProcessingConfig:
        with self.database.transaction(write=True) as session:
            value = ProcessingConfig.model_validate(control(session).model_dump() | changes)
            session.merge(ProcessingControl(id=1, **value.model_dump()))
            return value

    def start(self, workload: Workload, mode: ProcessingMode | None = None) -> list[int]:
        comparison = mode is None
        modes = (ProcessingMode.NAIVE, ProcessingMode.RESILIENT) if comparison else (mode,)
        with self.database.transaction(write=True) as session:
            if workload.idempotency_key:
                match = session.scalar(
                    select(SimulationRun).where(
                        SimulationRun.submission_key == workload.idempotency_key
                    )
                )
                if match is not None:
                    same = (
                        match.managed
                        and bool(match.comparison_id) == comparison
                        and match.mode == modes[0]
                        and match.requested_count == workload.request_count
                        and match.configuration == workload.config.model_dump(mode="json")
                    )
                    if not same:
                        raise QueueProblem(
                            409, "idempotency_conflict", "The key identifies another workload."
                        )
                    if match.comparison_id is None:
                        return [match.id]
                    return list(
                        session.scalars(
                            select(SimulationRun.id)
                            .where(SimulationRun.comparison_id == match.comparison_id)
                            .order_by(SimulationRun.id)
                        )
                    )

            active = (
                session.scalar(
                    select(func.count())
                    .select_from(SimulationRun)
                    .where(SimulationRun.managed.is_(True), SimulationRun.status.in_(ACTIVE_RUNS))
                )
                or 0
            )
            if active + len(modes) > MAX_ACTIVE_RUNS:
                raise QueueProblem(
                    429, "run_capacity", "Too many active runs. Finish or reset a run first."
                )
            now = self.clock.now()
            ids = []
            comparison_id = str(uuid4()) if comparison else None
            for kind in modes:
                run = SimulationRun(
                    managed=True,
                    mode=kind,
                    created_at=now,
                    requested_count=workload.request_count,
                    comparison_id=comparison_id,
                    submission_key=workload.idempotency_key if not ids else None,
                    configuration=workload.config.model_dump(mode="json"),
                )
                session.add(run)
                session.flush()
                ids.append(run.id)
                operations = tuple(Operation)
                for number in range(1, workload.request_count + 1):
                    body = Submission(
                        request_id=uuid4(),
                        idempotency_key=f"demo-{number}",
                        customer_id=f"demo-{number}",
                        operation_type=operations[(number - 1) % len(operations)],
                        payload={"record_number": number},
                    )
                    session.add(self._job(run, body, now, workload.config.max_attempts))
            return ids

    @staticmethod
    def _job(run: SimulationRun, body: Submission, now: datetime, max_attempts: int) -> ApiRequest:
        return ApiRequest(
            run_id=run.id,
            endpoint=body.operation_type.value,
            request_uid=str(body.request_id),
            idempotency_key=body.idempotency_key,
            payload_metadata={
                "customer_id": body.customer_id,
                "payload": body.payload.model_dump(),
            },
            state=JobState.PENDING,
            next_attempt_at=now,
            submitted_at=now,
            max_attempts=1 if run.mode == ProcessingMode.NAIVE else max_attempts,
        )

    def submit(self, run_id: int, body: Submission) -> tuple[int, bool]:
        with self.database.transaction(write=True) as session:
            run = require_run(session, run_id)
            existing = session.scalar(
                select(ApiRequest)
                .where(
                    ApiRequest.run_id == run_id,
                    or_(
                        ApiRequest.idempotency_key == body.idempotency_key,
                        ApiRequest.request_uid == str(body.request_id),
                    ),
                )
                .order_by(ApiRequest.id)
            )
            if existing is not None:
                if self._body(existing) != body:
                    raise QueueProblem(
                        409, "idempotency_conflict", "The key or request ID identifies another job."
                    )
                return existing.id, True
            if run.status not in ACTIVE_RUNS:
                raise QueueProblem(
                    409, "run_finished", "Start a new run to submit another request."
                )
            config = SimulationConfig.model_validate(run.configuration)
            depth = (
                session.scalar(
                    select(func.count())
                    .select_from(ApiRequest)
                    .where(ApiRequest.run_id == run_id, ApiRequest.state.in_(UNFINISHED))
                )
                or 0
            )
            if depth >= config.queue_limit:
                raise QueueProblem(
                    429, "queue_full", "This run's queue has reached its configured limit."
                )
            job = self._job(run, body, self.clock.now(), config.max_attempts)
            session.add(job)
            session.flush()
            return job.id, False

    @staticmethod
    def _body(job: ApiRequest) -> Submission:
        return Submission(
            request_id=job.request_uid,
            idempotency_key=job.idempotency_key,
            operation_type=job.endpoint,
            **(job.payload_metadata or {}),
        )

    def runnable(self) -> list[tuple[int, ProcessingMode]]:
        with self.database.transaction() as session:
            rows = session.execute(
                select(SimulationRun.id, SimulationRun.mode)
                .where(
                    SimulationRun.managed.is_(True),
                    SimulationRun.status.in_(ACTIVE_RUNS),
                    select(ApiRequest.id)
                    .where(
                        ApiRequest.run_id == SimulationRun.id,
                        ApiRequest.state.in_(WAITING),
                        ApiRequest.next_attempt_at <= self.clock.now(),
                    )
                    .exists(),
                )
                .order_by(SimulationRun.id)
            )
            return [(run_id, mode) for run_id, mode in rows]

    def claim(self, run_id: int) -> Claim | None:
        with self.database.transaction(write=True) as session:
            now = self.clock.now()
            run = session.get(SimulationRun, run_id)
            if (
                run is None
                or not run.managed
                or run.status not in ACTIVE_RUNS
                or not control(session).enabled
            ):
                return None
            job = session.scalar(
                select(ApiRequest)
                .where(
                    ApiRequest.run_id == run_id,
                    ApiRequest.state.in_(WAITING),
                    ApiRequest.next_attempt_at <= now,
                    ApiRequest.attempt_count < ApiRequest.max_attempts,
                )
                .order_by(ApiRequest.next_attempt_at, ApiRequest.id)
                .limit(1)
            )
            if job is None:
                return None
            if run.mode == ProcessingMode.RESILIENT:
                processing = (
                    session.scalar(
                        select(func.count())
                        .select_from(ApiRequest)
                        .where(
                            ApiRequest.run_id == run_id,
                            ApiRequest.state == JobState.PROCESSING,
                        )
                    )
                    or 0
                )
                if not permits_claim(run, now, processing):
                    return None
            config = SimulationConfig.model_validate(run.configuration)
            token = str(uuid4())
            attempt = job.attempt_count + 1
            claimed = session.execute(
                update(ApiRequest)
                .where(
                    ApiRequest.id == job.id,
                    ApiRequest.state == job.state,
                    ApiRequest.attempt_count == job.attempt_count,
                )
                .values(
                    state=JobState.PROCESSING,
                    status=RequestStatus.RUNNING,
                    attempt_count=attempt,
                    last_attempt_at=now,
                    next_attempt_at=None,
                    lease_token=token,
                    lease_expires_at=now + timedelta(seconds=max(5, config.timeout_ms / 1000 + 3)),
                )
                .execution_options(synchronize_session=False)
            )
            if claimed.rowcount != 1:
                return None
            session.add(
                RequestAttempt(
                    request_id=job.id,
                    number=attempt,
                    started_at=now,
                    duration_ms=0,
                    circuit_state=run.circuit_state,
                )
            )
            run.status = RunStatus.RUNNING
            run.started_at = run.started_at or now
            return Claim(
                job.id,
                run_id,
                token,
                attempt,
                str(job.correlation_id),
                run.mode,
                config,
                self._body(job),
                job.state,
                run.circuit_state,
            )

    def finish(
        self, claim: Claim, outcome: Outcome, jitter: Callable[[], float]
    ) -> Transition | None:
        with self.database.transaction(write=True) as session:
            now = self.clock.now()
            job = session.scalar(
                select(ApiRequest).where(
                    ApiRequest.id == claim.id,
                    ApiRequest.state == JobState.PROCESSING,
                    ApiRequest.lease_token == claim.token,
                    ApiRequest.lease_expires_at > now,
                )
            )
            if job is None:
                return None
            run = job.run
            delay = None
            if outcome.category is None:
                state = JobState.COMPLETED
            elif run.mode == ProcessingMode.NAIVE or not outcome.retryable:
                state = JobState.FAILED
            elif job.attempt_count >= job.max_attempts:
                state = JobState.DEAD_LETTER
            else:
                state = JobState.RATE_LIMITED if outcome.status == 429 else JobState.RETRY_SCHEDULED
                delay = backoff(claim.attempt, claim.config, outcome.retry_after, jitter)
            if outcome.status == 429:
                run.first_throttled_at = run.first_throttled_at or now
                run.last_throttled_at = now
                if run.mode == ProcessingMode.RESILIENT:
                    until = now + timedelta(
                        seconds=outcome.retry_after or claim.config.base_delay_seconds
                    )
                    run.cooldown_until = max(run.cooldown_until or until, until)
            if run.mode == ProcessingMode.RESILIENT:
                record_outcome(
                    run, outcome, claim.circuit == CircuitState.HALF_OPEN, now, claim.config
                )
            attempt = session.scalars(
                select(RequestAttempt).where(
                    RequestAttempt.request_id == job.id, RequestAttempt.number == claim.attempt
                )
            ).one()
            attempt.duration_ms = outcome.duration_ms
            attempt.http_status = outcome.status
            attempt.error_category = outcome.category
            attempt.retry_after_seconds = outcome.retry_after
            attempt.retry_delay_ms = round(delay * 1000) if delay is not None else None
            attempt.replayed = outcome.replayed
            return self._release(session, job, attempt, state, now, outcome.error_code, delay)

    @staticmethod
    def _release(
        session: Session,
        job: ApiRequest,
        attempt: RequestAttempt,
        state: JobState,
        now: datetime,
        error: str | None,
        delay: float | None,
    ) -> Transition:
        set_state(job, state)
        run = job.run
        job.response_status = attempt.http_status
        job.last_error = error
        job.lease_token = job.lease_expires_at = None
        job.next_attempt_at = now + timedelta(seconds=delay) if delay is not None else None
        job.completed_at = None if state in WAITING else now
        attempt.finished_at = now
        attempt.result_state = state
        attempt.error_code = error
        attempt.circuit_state = run.circuit_state
        session.flush()
        close_run(session, run, now)
        return Transition(
            job.id,
            run.id,
            str(job.correlation_id),
            attempt.number,
            state,
            run.circuit_state,
            attempt.retry_delay_ms,
        )

    def recover_expired(self) -> list[Transition]:
        now = self.clock.now()
        with self.database.transaction() as session:
            expired = select(ApiRequest.id).where(
                ApiRequest.state == JobState.PROCESSING, ApiRequest.lease_expires_at <= now
            )
            if session.scalar(expired.limit(1)) is None:
                return []
        recovered = []
        with self.database.transaction(write=True) as session:
            for job in session.scalars(
                select(ApiRequest).where(ApiRequest.id.in_(expired)).limit(100)
            ):
                attempt = session.scalars(
                    select(RequestAttempt).where(
                        RequestAttempt.request_id == job.id,
                        RequestAttempt.number == job.attempt_count,
                    )
                ).one()
                state = (
                    JobState.RETRY_SCHEDULED
                    if job.attempt_count < job.max_attempts
                    else (
                        JobState.FAILED
                        if job.run.mode == ProcessingMode.NAIVE
                        else JobState.DEAD_LETTER
                    )
                )
                recovered.append(
                    self._release(
                        session,
                        job,
                        attempt,
                        state,
                        now,
                        "lease_expired",
                        0 if state == JobState.RETRY_SCHEDULED else None,
                    )
                )
        return recovered

    def reset(self) -> int:
        with self.database.transaction(write=True) as session:
            if control(session).enabled:
                raise QueueProblem(
                    409, "pause_required", "Pause processing before resetting simulations."
                )
            ids = list(
                session.scalars(select(SimulationRun.id).where(SimulationRun.managed.is_(True)))
            )
            jobs = select(ApiRequest.id).where(ApiRequest.run_id.in_(ids))
            if (
                session.scalar(jobs.where(ApiRequest.state == JobState.PROCESSING).limit(1))
                is not None
            ):
                raise QueueProblem(
                    409, "workers_active", "Wait for in-flight requests or leases to finish."
                )
            session.execute(delete(RecoveryAlert).where(RecoveryAlert.run_id.in_(ids)))
            session.execute(delete(RequestAttempt).where(RequestAttempt.request_id.in_(jobs)))
            session.execute(delete(ApiRequest).where(ApiRequest.run_id.in_(ids)))
            session.execute(
                delete(MockReceipt).where(MockReceipt.scope.in_([str(value) for value in ids]))
            )
            session.execute(update(Incident).where(Incident.run_id.in_(ids)).values(run_id=None))
            session.execute(delete(SimulationRun).where(SimulationRun.id.in_(ids)))
            return len(ids)
