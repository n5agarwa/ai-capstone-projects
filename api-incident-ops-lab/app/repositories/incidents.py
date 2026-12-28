from datetime import UTC, datetime, time

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.models import Incident
from app.models.incident import IncidentStatus, Severity
from app.schemas.incident import IncidentFilters, IncidentSort, SortOrder


def get(session: Session, incident_id: int) -> Incident | None:
    return session.scalar(
        select(Incident)
        .where(Incident.id == incident_id, Incident.deleted_at.is_(None))
        .options(selectinload(Incident.events), selectinload(Incident.history))
    )


def list_page(session: Session, filters: IncidentFilters) -> tuple[list[Incident], int]:
    criteria = [Incident.deleted_at.is_(None)]
    if filters.status is not None:
        criteria.append(Incident.status == filters.status)
    if filters.severity is not None:
        criteria.append(Incident.severity == filters.severity)
    if filters.affected_service is not None:
        criteria.append(Incident.affected_service == filters.affected_service)
    if filters.date_from is not None:
        criteria.append(Incident.created_at >= datetime.combine(filters.date_from, time.min, UTC))
    if filters.date_to is not None:
        criteria.append(Incident.created_at <= datetime.combine(filters.date_to, time.max, UTC))
    if filters.q:
        criteria.append(
            or_(
                *(
                    field.icontains(filters.q, autoescape=True)
                    for field in (
                        Incident.title,
                        Incident.description,
                        Incident.affected_service,
                        Incident.error_category,
                        Incident.assigned_engineer,
                    )
                )
            )
        )

    total = session.scalar(select(func.count()).select_from(Incident).where(*criteria)) or 0
    statement = select(Incident).where(*criteria)
    descending = filters.sort_order == SortOrder.DESC
    if filters.sort_by == IncidentSort.SEVERITY:
        rank = case(
            {Severity.LOW: 1, Severity.MEDIUM: 2, Severity.HIGH: 3, Severity.CRITICAL: 4},
            value=Incident.severity,
        )
        statement = statement.order_by(
            rank.desc() if descending else rank.asc(),
            Incident.created_at.desc(),
            Incident.id.desc(),
        )
    elif descending:
        statement = statement.order_by(Incident.created_at.desc(), Incident.id.desc())
    else:
        statement = statement.order_by(Incident.created_at.asc(), Incident.id.asc())
    statement = statement.offset((filters.page - 1) * filters.page_size).limit(filters.page_size)
    return list(session.scalars(statement)), total


def counts(session: Session) -> list[tuple[Severity, IncidentStatus, int]]:
    rows = session.execute(
        select(Incident.severity, Incident.status, func.count())
        .where(Incident.deleted_at.is_(None))
        .group_by(Incident.severity, Incident.status)
    )
    return [(severity, status, count) for severity, status, count in rows]


def recent(session: Session, limit: int) -> list[Incident]:
    return list(
        session.scalars(
            select(Incident)
            .where(Incident.deleted_at.is_(None))
            .order_by(Incident.created_at.desc(), Incident.id.desc())
            .limit(limit)
        )
    )


def affected_services(session: Session) -> list[str]:
    return list(
        session.scalars(
            select(Incident.affected_service)
            .where(Incident.deleted_at.is_(None))
            .distinct()
            .order_by(Incident.affected_service)
        )
    )
