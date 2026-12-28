from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, enum_type, utc_now


class ProcessingMode(StrEnum):
    NAIVE = "naive"
    RESILIENT = "resilient"


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class RequestStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ErrorCategory(StrEnum):
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    UNEXPECTED_RESPONSE = "unexpected_response"


class JobState(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    RATE_LIMITED = "rate_limited"
    RETRY_SCHEDULED = "retry_scheduled"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD_LETTER = "dead_letter"


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class SimulationRun(Base):
    __tablename__ = "simulation_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    mode: Mapped[ProcessingMode] = mapped_column(enum_type(ProcessingMode))
    status: Mapped[RunStatus] = mapped_column(enum_type(RunStatus), default=RunStatus.PENDING)
    submission_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    configuration: Mapped[dict[str, int | float | str | bool]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    started_at: Mapped[datetime | None]
    completed_at: Mapped[datetime | None]
    managed: Mapped[bool] = mapped_column(server_default=text("0"))
    comparison_id: Mapped[str | None] = mapped_column(String(36), index=True)
    requested_count: Mapped[int] = mapped_column(server_default=text("0"))
    cooldown_until: Mapped[datetime | None]
    first_throttled_at: Mapped[datetime | None]
    last_throttled_at: Mapped[datetime | None]
    circuit_state: Mapped[CircuitState] = mapped_column(
        enum_type(CircuitState), server_default=CircuitState.CLOSED.value
    )
    circuit_failures: Mapped[int] = mapped_column(server_default=text("0"))
    circuit_opened_at: Mapped[datetime | None]
    circuit_until: Mapped[datetime | None]

    requests: Mapped[list[ApiRequest]] = relationship(back_populates="run")


class ApiRequest(Base):
    __tablename__ = "api_requests"
    __table_args__ = (
        UniqueConstraint("run_id", "idempotency_key", name="uq_api_requests_run_key"),
        Index("ix_api_requests_queue", "run_id", "status", "next_attempt_at", "id"),
        Index("ix_api_requests_due", "run_id", "state", "next_attempt_at", "id"),
        Index("ix_api_requests_lease", "state", "lease_expires_at"),
        Index("ux_api_requests_run_request_uid", "run_id", "request_uid", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("simulation_runs.id"))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    correlation_id: Mapped[UUID] = mapped_column(default=uuid4, unique=True)
    endpoint: Mapped[str] = mapped_column(String(120))
    status: Mapped[RequestStatus] = mapped_column(
        enum_type(RequestStatus), default=RequestStatus.QUEUED
    )
    submitted_at: Mapped[datetime] = mapped_column(default=utc_now)
    next_attempt_at: Mapped[datetime | None] = mapped_column(default=utc_now)
    completed_at: Mapped[datetime | None]
    request_uid: Mapped[str | None] = mapped_column(String(36))
    payload_metadata: Mapped[dict | None] = mapped_column(JSON)
    state: Mapped[JobState | None] = mapped_column(enum_type(JobState))
    attempt_count: Mapped[int] = mapped_column(server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(server_default=text("1"))
    last_attempt_at: Mapped[datetime | None]
    lease_token: Mapped[str | None] = mapped_column(String(36))
    lease_expires_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(String(40))
    response_status: Mapped[int | None]

    run: Mapped[SimulationRun] = relationship(back_populates="requests")
    attempts: Mapped[list[RequestAttempt]] = relationship(
        back_populates="request", order_by=lambda: RequestAttempt.number
    )


class RequestAttempt(Base):
    __tablename__ = "request_attempts"
    __table_args__ = (
        UniqueConstraint("request_id", "number", name="uq_request_attempts_request_number"),
        CheckConstraint("number > 0", name="ck_request_attempts_number"),
        CheckConstraint("duration_ms >= 0", name="ck_request_attempts_duration"),
        CheckConstraint("http_status BETWEEN 100 AND 599", name="ck_request_attempts_http_status"),
        CheckConstraint("retry_after_seconds >= 0", name="ck_request_attempts_retry_after"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("api_requests.id"))
    number: Mapped[int]
    started_at: Mapped[datetime] = mapped_column(default=utc_now)
    duration_ms: Mapped[int]
    http_status: Mapped[int | None]
    error_category: Mapped[ErrorCategory | None] = mapped_column(enum_type(ErrorCategory))
    retry_after_seconds: Mapped[int | None]
    finished_at: Mapped[datetime | None]
    result_state: Mapped[JobState | None] = mapped_column(enum_type(JobState))
    error_code: Mapped[str | None] = mapped_column(String(40))
    retry_delay_ms: Mapped[int | None]
    circuit_state: Mapped[CircuitState | None] = mapped_column(enum_type(CircuitState))
    replayed: Mapped[bool] = mapped_column(server_default=text("0"))

    request: Mapped[ApiRequest] = relationship(back_populates="attempts")
