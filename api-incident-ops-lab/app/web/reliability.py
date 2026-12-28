from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.api.mock import MockDep
from app.api.reliability import ObservationDep, QueueDep, ResourceId
from app.models.simulation import ProcessingMode, RunStatus
from app.repositories.queue import QueueProblem
from app.schemas.reliability import (
    Fault,
    ProcessingConfig,
    ResetConfirmation,
    SimulationConfig,
    Workload,
)
from app.services.history import Filters, history
from app.web.incidents import read_form
from app.web.templating import render

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)
PAGE_SIZE = 25
START_FIELDS = {
    "mode",
    "request_count",
    "capacity",
    "window_seconds",
    "latency_ms",
    "timeout_ms",
    "fault",
    "fault_every",
    "outage_seconds",
}


def return_to_lab(request: Request, run_id: int | None = None) -> RedirectResponse:
    path = request.url_for("reliability_dashboard").path
    return RedirectResponse(
        f"{path}?run_id={run_id}" if run_id is not None else path, status_code=303
    )


@router.get("/reliability", name="reliability_dashboard")
def recovery_dashboard(
    request: Request,
    observations: ObservationDep,
    queue: QueueDep,
    run_id: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    page: Annotated[int, Query(ge=1, le=1000)] = 1,
) -> Response:
    runs = observations.runs()
    selected = run_id or (runs[0].id if runs else None)
    run = observations.run(selected) if selected is not None else None
    jobs = observations.jobs(run.id, (page - 1) * PAGE_SIZE, PAGE_SIZE) if run else []
    comparison = observations.comparisons(run.comparison_id) if run and run.comparison_id else []
    return render(
        request,
        "reliability.html",
        run=run,
        jobs=jobs,
        runs=runs,
        comparison=comparison,
        page=page,
        page_size=PAGE_SIZE,
        settings=queue.config(),
        now=queue.clock.now(),
        default_config=SimulationConfig(),
        faults=tuple(Fault),
    )


@router.post("/reliability/start", name="reliability_start")
async def launch(request: Request, queue: QueueDep) -> Response:
    fields = await read_form(request, START_FIELDS)
    mode = fields.pop("mode", "comparison")
    count = fields.pop("request_count", 100)
    try:
        config = SimulationConfig.model_validate(fields)
        workload = Workload.model_validate({"request_count": count, "config": config})
        if not workload.request_count:
            raise ValueError("Enter at least one synthetic request.")
        kind = None if mode == "comparison" else ProcessingMode(mode)
    except ValueError as exc:
        message = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
        raise QueueProblem(422, "invalid_workload", message) from exc
    ids = await run_in_threadpool(queue.start, workload, kind)
    return return_to_lab(request, ids[-1])


@router.post("/reliability/controls", name="reliability_controls")
async def controls(request: Request, queue: QueueDep) -> Response:
    fields = await read_form(request, (*ProcessingConfig.model_fields, "run_id"))
    selected = fields.pop("run_id", "")
    try:
        await run_in_threadpool(queue.update_config, fields)
    except ValidationError as exc:
        raise QueueProblem(422, "invalid_controls", exc.errors()[0]["msg"]) from exc
    return return_to_lab(
        request, int(selected) if selected.isdigit() and len(selected) < 20 else None
    )


@router.post("/reliability/reset", name="reliability_reset")
async def reset(request: Request, queue: QueueDep, mock: MockDep) -> Response:
    fields = await read_form(request, ResetConfirmation.model_fields)
    if fields.get("confirmation") != "RESET":
        raise QueueProblem(
            422, "confirmation_required", "Type RESET to confirm the simulation reset."
        )
    await run_in_threadpool(queue.reset)
    mock.forget_runs()
    return return_to_lab(request)


@router.get("/reliability/requests/{job_id}", name="reliability_request")
def troubleshoot(job_id: ResourceId, request: Request, observations: ObservationDep) -> Response:
    return render(request, "reliability_request.html", job=observations.job(job_id))


@router.get("/history", name="history")
def monitoring(
    request: Request, observations: ObservationDep, filters: Annotated[Filters, Query()]
) -> Response:
    return render(
        request,
        "history.html",
        data=history(observations, filters),
        filters=filters,
        modes=tuple(ProcessingMode),
        run_statuses=tuple(RunStatus),
    )
