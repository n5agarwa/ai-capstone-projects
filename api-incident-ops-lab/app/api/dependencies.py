from typing import Annotated, cast

from fastapi import Depends, Path, Request

from app.repositories.database import Database
from app.services.incidents import IncidentService


def get_database(request: Request) -> Database:
    return cast(Database, request.app.state.database)


def get_incident_service(database: Annotated[Database, Depends(get_database)]) -> IncidentService:
    return IncidentService(database)


IncidentServiceDep = Annotated[IncidentService, Depends(get_incident_service)]
IncidentId = Annotated[int, Path(ge=1, le=2**63 - 1, description="Persistent incident ID")]
