from typing import Annotated

from fastapi import APIRouter, Query, Request, Response, status

from app.api.dependencies import IncidentId, IncidentServiceDep
from app.api.errors import ErrorResponse
from app.schemas.incident import (
    IncidentCreate,
    IncidentDetail,
    IncidentFilters,
    IncidentPage,
    IncidentUpdate,
)

router = APIRouter(
    prefix="/api/incidents",
    tags=["Incidents"],
    responses={
        422: {"model": ErrorResponse, "description": "Request or incident validation failed"},
        503: {"model": ErrorResponse, "description": "Incident storage unavailable"},
    },
)
NOT_FOUND = {"model": ErrorResponse, "description": "Incident not found"}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_incident(
    payload: IncidentCreate, request: Request, response: Response, service: IncidentServiceDep
) -> IncidentDetail:
    """Create an open incident and record its creation event."""
    incident = service.create(payload)
    response.headers["Location"] = request.url_for(
        "api_incident_detail", incident_id=incident.id
    ).path
    return incident


@router.get("")
def list_incidents(
    filters: Annotated[IncidentFilters, Query()], service: IncidentServiceDep
) -> IncidentPage:
    """Search and filter incidents with stable sorting and pagination."""
    return service.list(filters)


@router.get("/{incident_id}", name="api_incident_detail", responses={404: NOT_FOUND})
def get_incident(incident_id: IncidentId, service: IncidentServiceDep) -> IncidentDetail:
    """Retrieve an incident, its events, and status history."""
    return service.get(incident_id)


@router.patch(
    "/{incident_id}",
    responses={
        404: NOT_FOUND,
        409: {"model": ErrorResponse, "description": "The status transition is not permitted"},
    },
)
def update_incident(
    incident_id: IncidentId, payload: IncidentUpdate, service: IncidentServiceDep
) -> IncidentDetail:
    """Update incident fields or record the next lifecycle transition or reopening."""
    return service.update(incident_id, payload)


@router.delete("/{incident_id}", status_code=status.HTTP_204_NO_CONTENT, responses={404: NOT_FOUND})
def delete_incident(incident_id: IncidentId, service: IncidentServiceDep) -> Response:
    """Remove an incident from active views while retaining its audit history."""
    service.delete(incident_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
