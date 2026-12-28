from typing import Annotated, cast

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse

from app.api.errors import error_json
from app.schemas.reliability import MockConfig, Submission
from app.simulators.external import ExternalAPI

router = APIRouter(prefix="/mock/external-api", tags=["Synthetic upstream"])
WORKER_CLIENT = ("incident-lab-worker", 0)


def get_mock(request: Request) -> ExternalAPI:
    return cast(ExternalAPI, request.app.state.external_api)


MockDep = Annotated[ExternalAPI, Depends(get_mock)]


@router.put("/config")
def configure_mock(payload: MockConfig, mock: MockDep) -> MockConfig:
    """Configure the standalone mock scope and restart its rate window."""
    mock.configure(payload)
    return payload


@router.post("/submit")
async def submit_mock(
    payload: Submission,
    request: Request,
    mock: MockDep,
    x_simulation_run: Annotated[int | None, Header(ge=1, le=2**63 - 1)] = None,
) -> JSONResponse:
    """Simulate a synthetic operation with rate limiting and durable idempotency."""
    if x_simulation_run is not None and tuple(request.client or ()) != WORKER_CLIENT:
        return error_json(
            403, "worker_scope_required", "Simulation scopes are reserved for the worker."
        )
    reply = await mock.submit(payload, x_simulation_run)
    return JSONResponse(reply.data, status_code=reply.status, headers=reply.headers)
