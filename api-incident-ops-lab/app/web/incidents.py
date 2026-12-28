from collections.abc import Iterable

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import IncidentId, IncidentServiceDep
from app.api.errors import PROBLEM_STATUS, ErrorField, validation_fields
from app.models.incident import IncidentStatus
from app.schemas.incident import IncidentCreate, IncidentDetail, IncidentFilters, IncidentUpdate
from app.services.incidents import NEXT_STATUS, IncidentProblem
from app.web.templating import render

router = APIRouter(include_in_schema=False, default_response_class=HTMLResponse)

OPTIONAL_FIELDS = {"error_category", "assigned_engineer", "root_cause", "resolution"}
STATUS_ACTION = {
    IncidentStatus.INVESTIGATING: "Start investigation",
    IncidentStatus.MITIGATED: "Mark as mitigated",
    IncidentStatus.RESOLVED: "Resolve incident",
    IncidentStatus.OPEN: "Reopen incident",
}


async def read_form(request: Request, fields: Iterable[str]) -> dict[str, str]:
    origin = request.headers.get("origin")
    if origin is not None and origin != f"{request.url.scheme}://{request.url.netloc}":
        raise HTTPException(403, "Submit this form from the incident dashboard.")
    if request.headers.get("content-type", "").split(";")[0] != "application/x-www-form-urlencoded":
        raise HTTPException(415, "Use a dashboard form to submit URL-encoded data.")
    async with request.form() as form:
        return {name: value for name in fields if isinstance(value := form.get(name), str)}


def render_form(
    request: Request,
    values: dict[str, object],
    *,
    incident_id: int | None = None,
    errors: list[ErrorField] | None = None,
    status_code: int = 200,
) -> Response:
    return render(
        request,
        "incident_form.html",
        status_code,
        incident_id=incident_id,
        values=values,
        errors=errors or [],
    )


def render_detail(
    request: Request,
    incident: IncidentDetail,
    *,
    values: dict[str, str] | None = None,
    errors: list[ErrorField] | None = None,
    status_code: int = 200,
) -> Response:
    target = NEXT_STATUS[incident.status]
    activity = [
        (event.created_at, event.kind.replace("_", " ").title(), event.message)
        for event in incident.events
    ]
    activity.extend(
        (
            entry.created_at,
            f"{entry.previous_status.title()} → {entry.new_status.title()}",
            entry.reason,
        )
        for entry in incident.history
    )
    activity.sort(key=lambda item: item[0], reverse=True)
    return render(
        request,
        "incident_detail.html",
        status_code,
        incident=incident,
        activity=activity,
        target=target,
        action=STATUS_ACTION[target],
        values=values or {},
        errors=errors or [],
    )


@router.get("/", name="dashboard")
def dashboard(request: Request, service: IncidentServiceDep) -> Response:
    values = {
        key: value
        for key in IncidentFilters.model_fields
        if (value := request.query_params.get(key, ""))
    }
    errors = []
    try:
        filters = IncidentFilters.model_validate(values)
    except ValidationError as exc:
        filters = IncidentFilters()
        errors = validation_fields(exc.errors())
    view = service.dashboard(filters)
    page_count = max(1, (view.listing.total + filters.page_size - 1) // filters.page_size)
    return render(
        request,
        "dashboard.html",
        422 if errors else 200,
        dashboard=view,
        filters=filters,
        values=values,
        errors=errors,
        page_count=page_count,
        filters_active=any(
            values.get(key)
            for key in (
                "q",
                "status",
                "severity",
                "affected_service",
                "date_from",
                "date_to",
            )
        ),
    )


@router.get("/incidents/new", name="new_incident")
def new_incident(request: Request) -> Response:
    return render_form(request, {})


@router.post("/incidents/new", name="submit_new_incident")
async def submit_new_incident(request: Request, service: IncidentServiceDep) -> Response:
    values = await read_form(request, IncidentCreate.model_fields)
    fields = incident_fields(values)
    try:
        payload = IncidentCreate.model_validate(fields)
    except ValidationError as exc:
        return render_form(request, values, errors=validation_fields(exc.errors()), status_code=422)
    incident = await run_in_threadpool(service.create, payload)
    return RedirectResponse(
        request.url_for("incident_detail", incident_id=incident.id).path, status_code=303
    )


@router.get("/incidents/{incident_id}", name="incident_detail")
def incident_detail(
    request: Request, incident_id: IncidentId, service: IncidentServiceDep
) -> Response:
    return render_detail(request, service.get(incident_id))


@router.get("/incidents/{incident_id}/edit", name="edit_incident")
def edit_incident(
    request: Request, incident_id: IncidentId, service: IncidentServiceDep
) -> Response:
    incident = service.get(incident_id)
    return render_form(
        request,
        incident.model_dump(include=set(IncidentCreate.model_fields)),
        incident_id=incident_id,
    )


@router.post("/incidents/{incident_id}/edit", name="submit_incident_edit")
async def submit_incident_edit(
    request: Request, incident_id: IncidentId, service: IncidentServiceDep
) -> Response:
    values = await read_form(request, IncidentCreate.model_fields)
    fields = incident_fields(values)
    try:
        payload = IncidentUpdate.model_validate(fields)
        await run_in_threadpool(service.update, incident_id, payload)
    except ValidationError as exc:
        return render_form(
            request,
            values,
            incident_id=incident_id,
            errors=validation_fields(exc.errors()),
            status_code=422,
        )
    except IncidentProblem as exc:
        if exc.code == "incident_not_found":
            raise
        return render_form(
            request,
            values,
            incident_id=incident_id,
            errors=[ErrorField(field=exc.field or "request", message=str(exc))],
            status_code=PROBLEM_STATUS[exc.code],
        )
    return RedirectResponse(
        request.url_for("incident_detail", incident_id=incident_id).path, status_code=303
    )


@router.post("/incidents/{incident_id}/status", name="submit_incident_status")
async def submit_incident_status(
    request: Request, incident_id: IncidentId, service: IncidentServiceDep
) -> Response:
    values = await read_form(request, ("status", "status_reason", "resolution"))
    fields = {key: value if value.strip() else None for key, value in values.items()}
    fields.setdefault("status", None)
    try:
        payload = IncidentUpdate.model_validate(fields)
        await run_in_threadpool(service.update, incident_id, payload)
    except ValidationError as exc:
        incident = await run_in_threadpool(service.get, incident_id)
        return render_detail(
            request,
            incident,
            values=values,
            errors=validation_fields(exc.errors()),
            status_code=422,
        )
    except IncidentProblem as exc:
        if exc.code == "incident_not_found":
            raise
        incident = await run_in_threadpool(service.get, incident_id)
        return render_detail(
            request,
            incident,
            values=values,
            errors=[ErrorField(field=exc.field or "request", message=str(exc))],
            status_code=PROBLEM_STATUS[exc.code],
        )
    return RedirectResponse(
        request.url_for("incident_detail", incident_id=incident_id).path, status_code=303
    )


def incident_fields(values: dict[str, str]) -> dict[str, str | None]:
    return {
        name: None if name in OPTIONAL_FIELDS and not value.strip() else value
        for name, value in values.items()
    }
