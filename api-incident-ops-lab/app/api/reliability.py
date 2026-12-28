from datetime import datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.mock import MockDep
from app.models.simulation import CircuitState, JobState, ProcessingMode, RunStatus
from app.repositories.queue import Queue, QueueProblem
from app.schemas.reliability import (
    ProcessingConfig,
    ResetConfirmation,
    RunCreate,
    Submission,
    Workload,
)
from app.services.history import Filters, History, history
from app.services.observations import Observations, RunMetrics, RunView

router = APIRouter(prefix="/api/v1", tags=["Reliability lab"])
ResourceId = Annotated[int, Path(ge=1, le=2**63 - 1)]


def get_queue(request: Request) -> Queue:
    return cast(Queue, request.app.state.queue)


def get_observations(request: Request) -> Observations:
    return cast(Observations, request.app.state.observations)


QueueDep = Annotated[Queue, Depends(get_queue)]
ObservationDep = Annotated[Observations, Depends(get_observations)]


class RunIndex(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    mode: ProcessingMode
    status: RunStatus
    created_at: datetime
    comparison_id: str | None


class JobView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: int
    request_uid: str
    operation: str = Field(validation_alias="endpoint")
    state: JobState
    attempt_count: int
    max_attempts: int
    submitted_at: datetime
    last_attempt_at: datetime | None
    next_attempt_at: datetime | None
    completed_at: datetime | None
    lease_expires_at: datetime | None
    last_error: str | None
    response_status: int | None
    correlation_id: UUID


class AttemptView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    number: int
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int
    http_status: int | None
    retry_after_seconds: int | None
    retry_delay_ms: int | None
    error_code: str | None
    result_state: JobState | None
    circuit_state: CircuitState | None
    replayed: bool


class JobDetail(JobView):
    attempts: list[AttemptView]


@router.post("/simulations", status_code=202)
def start_run(body: RunCreate, queue: QueueDep) -> dict[str, int]:
    """Enqueue a bounded synthetic workload in a new simulation run."""
    return {"run_id": queue.start(body, body.mode)[0]}


@router.get("/simulations")
def list_runs(observations: ObservationDep) -> list[RunIndex]:
    return [RunIndex.model_validate(run) for run in observations.runs()]


@router.post("/simulations/reset")
def reset_runs(body: ResetConfirmation, queue: QueueDep, mock: MockDep) -> dict[str, int]:
    """Reset managed simulation activity after pausing and confirming RESET."""
    count = queue.reset()
    mock.forget_runs()
    return {"removed_runs": count}


@router.get("/simulations/{run_id}")
def get_run(run_id: ResourceId, observations: ObservationDep) -> RunView:
    return observations.run(run_id)


@router.post("/simulations/{run_id}/requests", status_code=202)
def submit_job(
    run_id: ResourceId,
    body: Submission,
    queue: QueueDep,
    response: Response,
) -> dict[str, int | bool]:
    job_id, replay = queue.submit(run_id, body)
    response.headers["Location"] = f"/api/v1/requests/{job_id}"
    if replay:
        response.status_code = 200
    return {"job_id": job_id, "replayed": replay}


@router.get("/simulations/{run_id}/requests")
def list_jobs(
    run_id: ResourceId,
    observations: ObservationDep,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[JobView]:
    return [JobView.model_validate(job) for job in observations.jobs(run_id, offset, limit)]


@router.get("/requests/{job_id}")
def get_job(job_id: ResourceId, observations: ObservationDep) -> JobDetail:
    return JobDetail.model_validate(observations.job(job_id))


@router.get("/requests/{job_id}/attempts")
def get_attempts(job_id: ResourceId, observations: ObservationDep) -> list[AttemptView]:
    return get_job(job_id, observations).attempts


@router.post("/comparisons", status_code=202)
def start_comparison(body: Workload, queue: QueueDep, observations: ObservationDep) -> dict:
    if body.request_count < 1:
        raise QueueProblem(
            422, "empty_workload", "A comparison needs at least one request per run."
        )
    ids = queue.start(body)
    return {"comparison_id": observations.run(ids[0]).comparison_id, "run_ids": ids}


@router.get("/comparisons/{comparison_id}")
def comparison(comparison_id: UUID, observations: ObservationDep) -> list[RunView]:
    return observations.comparisons(str(comparison_id))


@router.get("/processing")
def processing(queue: QueueDep) -> ProcessingConfig:
    return queue.config()


@router.put("/processing")
def update_processing(body: ProcessingConfig, queue: QueueDep) -> ProcessingConfig:
    return queue.config(body)


@router.get("/metrics")
def get_metrics(
    run_id: Annotated[int, Query(ge=1, le=2**63 - 1)], observations: ObservationDep
) -> RunMetrics:
    return observations.run(run_id).metrics


@router.get("/history")
def monitoring(observations: ObservationDep, filters: Annotated[Filters, Query()]) -> History:
    return history(observations, filters)
