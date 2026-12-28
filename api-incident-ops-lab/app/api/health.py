import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.exc import SQLAlchemyError

from app.api.dependencies import get_database
from app.repositories.database import Database
from app.schemas.health import LivenessResponse, ReadinessResponse

logger = logging.getLogger(__name__)
router = APIRouter(tags=["Health"])


@router.get("/health")
def liveness() -> LivenessResponse:
    return LivenessResponse()


@router.get(
    "/ready",
    responses={503: {"model": ReadinessResponse, "description": "Database unavailable"}},
)
def readiness(
    response: Response, database: Annotated[Database, Depends(get_database)]
) -> ReadinessResponse:
    try:
        database.check_readable()
    except SQLAlchemyError as exc:
        logger.warning("Readiness database check failed (%s)", type(exc).__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(status="unavailable")
    return ReadinessResponse(status="ready")
