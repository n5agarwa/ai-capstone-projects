from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, enum_type, utc_now

if TYPE_CHECKING:
    from app.models.simulation import SimulationRun


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class IncidentStatus(StrEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    MITIGATED = "mitigated"
    RESOLVED = "resolved"


class IncidentEventKind(StrEnum):
    CREATED = "created"
    UPDATED = "updated"
    STATUS_CHANGED = "status_changed"
    NOTE = "note"
    THROTTLING_DETECTED = "throttling_detected"
    RECOVERY_STARTED = "recovery_started"
    RECOVERY_FINISHED = "recovery_finished"


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        CheckConstraint(
            "(status = 'resolved' AND resolved_at IS NOT NULL "
            "AND resolution IS NOT NULL AND length(trim(resolution)) > 0) "
            "OR (status <> 'resolved' AND resolved_at IS NULL)",
            name="ck_incidents_resolution_state",
        ),
        Index("ix_incidents_created_at_id", "created_at", "id"),
        Index(
            "ix_incidents_active_state",
            "status",
            "severity",
            sqlite_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_incidents_active_service",
            "affected_service",
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("simulation_runs.id"), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    severity: Mapped[Severity] = mapped_column(enum_type(Severity))
    status: Mapped[IncidentStatus] = mapped_column(
        enum_type(IncidentStatus), default=IncidentStatus.OPEN
    )
    affected_service: Mapped[str] = mapped_column(
        String(120, collation="NOCASE"), server_default="Unspecified"
    )
    error_category: Mapped[str | None] = mapped_column(String(80))
    assigned_engineer: Mapped[str | None] = mapped_column(String(120))
    root_cause: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=utc_now, onupdate=utc_now)
    resolved_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]

    run: Mapped[SimulationRun | None] = relationship()
    events: Mapped[list[IncidentEvent]] = relationship(
        back_populates="incident", order_by=lambda: (IncidentEvent.created_at, IncidentEvent.id)
    )
    history: Mapped[list[IncidentHistory]] = relationship(
        back_populates="incident",
        order_by=lambda: (IncidentHistory.created_at, IncidentHistory.id),
    )


class IncidentEvent(Base):
    __tablename__ = "incident_events"
    __table_args__ = (Index("ix_incident_events_timeline", "incident_id", "created_at", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"))
    kind: Mapped[IncidentEventKind] = mapped_column(enum_type(IncidentEventKind))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)

    incident: Mapped[Incident] = relationship(back_populates="events")


class IncidentHistory(Base):
    __tablename__ = "incident_history"
    __table_args__ = (
        CheckConstraint("previous_status <> new_status", name="ck_incident_history_status_changed"),
        CheckConstraint("length(trim(reason)) > 0", name="ck_incident_history_reason"),
        Index("ix_incident_history_timeline", "incident_id", "created_at", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"))
    previous_status: Mapped[IncidentStatus] = mapped_column(enum_type(IncidentStatus))
    new_status: Mapped[IncidentStatus] = mapped_column(enum_type(IncidentStatus))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)

    incident: Mapped[Incident] = relationship(back_populates="history")
