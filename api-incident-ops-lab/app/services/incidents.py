from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy.orm import Session

from app.models import Incident, IncidentEvent, IncidentHistory
from app.models.base import utc_now
from app.models.incident import IncidentEventKind, IncidentStatus, Severity
from app.repositories import incidents as repository
from app.repositories.database import Database
from app.schemas.incident import (
    IncidentCreate,
    IncidentDetail,
    IncidentFilters,
    IncidentPage,
    IncidentRead,
    IncidentUpdate,
)

NEXT_STATUS = {
    IncidentStatus.OPEN: IncidentStatus.INVESTIGATING,
    IncidentStatus.INVESTIGATING: IncidentStatus.MITIGATED,
    IncidentStatus.MITIGATED: IncidentStatus.RESOLVED,
    IncidentStatus.RESOLVED: IncidentStatus.OPEN,
}

ProblemCode = Literal[
    "incident_not_found", "invalid_transition", "missing_reason", "missing_resolution"
]


class IncidentProblem(Exception):
    def __init__(self, code: ProblemCode, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.field = field


@dataclass(frozen=True)
class Dashboard:
    listing: IncidentPage
    total: int
    open: int
    critical: int
    resolved: int
    severity_counts: dict[Severity, int]
    recent: list[IncidentRead]
    services: list[str]


class IncidentService:
    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def _require_incident(session: Session, incident_id: int) -> Incident:
        incident = repository.get(session, incident_id)
        if incident is None:
            raise IncidentProblem("incident_not_found", f"Incident #{incident_id} was not found.")
        return incident

    @staticmethod
    def _list_page(session: Session, filters: IncidentFilters) -> IncidentPage:
        incidents, total = repository.list_page(session, filters)
        return IncidentPage(
            items=[IncidentRead.model_validate(incident) for incident in incidents],
            page=filters.page,
            page_size=filters.page_size,
            total=total,
        )

    def list(self, filters: IncidentFilters) -> IncidentPage:
        with self.database.transaction() as session:
            return self._list_page(session, filters)

    def dashboard(self, filters: IncidentFilters) -> Dashboard:
        with self.database.transaction() as session:
            severity_counts = {severity: 0 for severity in Severity}
            status_counts = {status: 0 for status in IncidentStatus}
            for severity, status, count in repository.counts(session):
                severity_counts[severity] += count
                status_counts[status] += count
            return Dashboard(
                listing=self._list_page(session, filters),
                total=sum(severity_counts.values()),
                open=status_counts[IncidentStatus.OPEN],
                critical=severity_counts[Severity.CRITICAL],
                resolved=status_counts[IncidentStatus.RESOLVED],
                severity_counts=severity_counts,
                recent=[
                    IncidentRead.model_validate(incident)
                    for incident in repository.recent(session, 5)
                ],
                services=repository.affected_services(session),
            )

    def get(self, incident_id: int) -> IncidentDetail:
        with self.database.transaction() as session:
            return IncidentDetail.model_validate(self._require_incident(session, incident_id))

    def create(self, payload: IncidentCreate) -> IncidentDetail:
        with self.database.transaction(write=True) as session:
            incident = self.create_record(session, payload, utc_now())
            return IncidentDetail.model_validate(incident)

    @staticmethod
    def create_record(session: Session, payload: IncidentCreate, now: datetime) -> Incident:
        incident = Incident(
            **payload.model_dump(), status=IncidentStatus.OPEN, created_at=now, updated_at=now
        )
        incident.events.append(
            IncidentEvent(
                kind=IncidentEventKind.CREATED, message="Incident opened.", created_at=now
            )
        )
        session.add(incident)
        session.flush()
        return incident

    def update(self, incident_id: int, payload: IncidentUpdate) -> IncidentDetail:
        with self.database.transaction(write=True) as session:
            incident = self._require_incident(session, incident_id)
            self.apply_update(incident, payload, utc_now())
            session.flush()
            return IncidentDetail.model_validate(incident)

    @staticmethod
    def apply_update(incident: Incident, payload: IncidentUpdate, now: datetime) -> None:
        previous = incident.status
        target = payload.status or previous
        updates = payload.model_dump(exclude_unset=True, exclude={"status", "status_reason"})
        updates = {
            field: value for field, value in updates.items() if getattr(incident, field) != value
        }
        if target != previous:
            if NEXT_STATUS[previous] != target:
                raise IncidentProblem(
                    "invalid_transition",
                    f"Cannot change status from {previous} to {target}.",
                    "status",
                )
            if payload.status_reason is None:
                raise IncidentProblem(
                    "missing_reason", "Enter a reason for the status change.", "status_reason"
                )
        if target == IncidentStatus.RESOLVED and not updates.get("resolution", incident.resolution):
            raise IncidentProblem(
                "missing_resolution", "Enter resolution notes before resolving.", "resolution"
            )

        for field, value in updates.items():
            setattr(incident, field, value)
        if updates:
            fields = ", ".join(field.replace("_", " ") for field in sorted(updates))
            incident.events.append(
                IncidentEvent(
                    kind=IncidentEventKind.UPDATED,
                    message=f"Updated {fields}.",
                    created_at=now,
                )
            )
        if target != previous:
            incident.status = target
            incident.resolved_at = now if target == IncidentStatus.RESOLVED else None
            incident.history.append(
                IncidentHistory(
                    previous_status=previous,
                    new_status=target,
                    reason=payload.status_reason,
                    created_at=now,
                )
            )
        if updates or target != previous:
            incident.updated_at = now

    def delete(self, incident_id: int) -> None:
        with self.database.transaction(write=True) as session:
            incident = self._require_incident(session, incident_id)
            incident.deleted_at = incident.updated_at = utc_now()
