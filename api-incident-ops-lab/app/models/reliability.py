from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ProcessingControl(Base):
    __tablename__ = "processing_control"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool]
    concurrency: Mapped[int]
    outbound_capacity: Mapped[int]
    outbound_window_seconds: Mapped[float]


class MockReceipt(Base):
    __tablename__ = "mock_receipts"
    __table_args__ = (UniqueConstraint("scope", "request_uid", name="uq_mock_scope_request"),)

    scope: Mapped[str] = mapped_column(String(48), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    request_uid: Mapped[str] = mapped_column(String(36))
    identity: Mapped[dict] = mapped_column(JSON)
    response: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime]


class RecoveryAlert(Base):
    __tablename__ = "recovery_alerts"
    __table_args__ = (UniqueConstraint("run_id", "condition", name="uq_recovery_alert_condition"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("simulation_runs.id"))
    condition: Mapped[str] = mapped_column(String(32))
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"))
    detected_at: Mapped[datetime]
    recovery_started_at: Mapped[datetime | None]
    recovered_at: Mapped[datetime | None]
