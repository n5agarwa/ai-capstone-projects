import logging
from collections.abc import Sequence

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from pydantic_core import ErrorDetails
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException

from app.repositories.queue import QueueProblem
from app.services.incidents import IncidentProblem
from app.web.templating import render

logger = logging.getLogger(__name__)

PROBLEM_STATUS = {
    "incident_not_found": 404,
    "invalid_transition": 409,
    "missing_reason": 422,
    "missing_resolution": 422,
}


class ErrorField(BaseModel):
    field: str
    message: str


class ErrorBody(BaseModel):
    code: str
    message: str
    fields: list[ErrorField] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    error: ErrorBody


def validation_fields(errors: Sequence[ErrorDetails]) -> list[ErrorField]:
    fields = []
    for error in errors:
        parts = error["loc"]
        if parts and parts[0] in {"body", "query", "path"}:
            parts = parts[1:]
        fields.append(
            ErrorField(field=".".join(map(str, parts)) or "request", message=error["msg"])
        )
    return fields


def is_api(request: Request) -> bool:
    prefix = request.scope.get("root_path", "").rstrip("/")
    path = request.url.path.removeprefix(prefix)
    return path == "/api" or path.startswith(("/api/", "/mock/"))


def error_json(
    status: int,
    code: str,
    message: str,
    *,
    fields: list[ErrorField] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    problem = ErrorBody(code=code, message=message, fields=fields or [])
    return JSONResponse(
        ErrorResponse(error=problem).model_dump(), status_code=status, headers=headers
    )


def register_error_handlers(application: FastAPI) -> None:
    @application.exception_handler(QueueProblem)
    async def queue_error(request: Request, exc: QueueProblem) -> Response:
        if is_api(request):
            return error_json(exc.status, exc.code, str(exc))
        return render(request, "error.html", exc.status, title="Recovery lab", message=str(exc))

    @application.exception_handler(IncidentProblem)
    async def incident_error(request: Request, exc: IncidentProblem) -> Response:
        message = str(exc)
        if not is_api(request):
            return render(
                request,
                "error.html",
                PROBLEM_STATUS[exc.code],
                title="Incident unavailable",
                message=message,
            )
        fields = [ErrorField(field=exc.field, message=message)] if exc.field else []
        return error_json(PROBLEM_STATUS[exc.code], exc.code, message, fields=fields)

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        if not is_api(request):
            return await request_validation_exception_handler(request, exc)
        return error_json(
            422,
            "validation_error",
            "Request validation failed.",
            fields=validation_fields(exc.errors()),
        )

    @application.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        if not is_api(request):
            return await http_exception_handler(request, exc)
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        headers = dict(exc.headers) if exc.headers else None
        return error_json(exc.status_code, code, str(exc.detail), headers=headers)

    @application.exception_handler(SQLAlchemyError)
    async def persistence_error(request: Request, exc: SQLAlchemyError) -> Response:
        status = 503 if isinstance(exc, OperationalError) else 500
        logger.error(
            "Incident persistence operation failed",
            extra={
                "error_type": type(exc).__name__,
                "http_method": request.method,
                "status_code": status,
            },
        )
        message = (
            "Incident storage is temporarily unavailable."
            if status == 503
            else ("The incident operation could not be completed.")
        )
        if is_api(request):
            return error_json(status, "storage_error", message)
        return render(request, "error.html", status, title="Storage unavailable", message=message)
