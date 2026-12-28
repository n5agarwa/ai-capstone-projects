from datetime import UTC, datetime
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from starlette.responses import Response

from app.models.incident import IncidentStatus, Severity

APP_DIRECTORY = Path(__file__).resolve().parent.parent
templates = Jinja2Templates(directory=APP_DIRECTORY / "templates")


def utc_label(value: datetime, *, full: bool = False) -> str:
    return value.astimezone(UTC).strftime("%b %d, %Y · %H:%M UTC" if full else "%b %d, %Y")


templates.env.filters["utc_label"] = utc_label
templates.env.globals.update(severities=tuple(Severity), statuses=tuple(IncidentStatus))


def render(request: Request, template: str, status_code: int = 200, **context: object) -> Response:
    return templates.TemplateResponse(
        request=request, name=template, context=context, status_code=status_code
    )
