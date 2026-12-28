from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models.simulation import ProcessingMode

SyntheticKey = Annotated[str, StringConstraints(pattern=r"^demo-[a-zA-Z0-9-]{1,75}$")]


class Operation(StrEnum):
    TRANSACTION_LOOKUP = "transaction_lookup"
    DISPUTE_SUBMISSION = "dispute_submission"
    CASE_UPDATE = "case_update"


class Fault(StrEnum):
    NONE = "none"
    SERVER_ERROR = "server_error"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    COMMITTED_TIMEOUT = "committed_timeout"
    PERMANENT = "permanent"


class SyntheticPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    record_number: int = Field(ge=1, le=1_000_000)
    priority: Literal["standard", "urgent"] = "standard"


class Submission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    customer_id: Annotated[str, StringConstraints(pattern=r"^demo-[0-9]{1,8}$")]
    operation_type: Operation
    payload: SyntheticPayload
    idempotency_key: SyntheticKey


class MockConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capacity: int = Field(default=20, ge=1, le=100)
    window_seconds: float = Field(default=5, ge=0.1, le=60)
    latency_ms: int = Field(default=35, ge=0, le=5000)
    timeout_ms: int = Field(default=600, ge=20, le=5000)
    outage_seconds: float = Field(default=0, ge=0, le=120)
    fault: Fault = Fault.NONE
    fault_every: int = Field(default=5, ge=1, le=500)
    permanent_status: Literal[400, 401, 403] = 400


class SimulationConfig(MockConfig):
    max_attempts: int = Field(default=8, ge=1, le=12)
    base_delay_seconds: float = Field(default=0.4, ge=0.05, le=30)
    max_delay_seconds: float = Field(default=8, ge=0.05, le=120)
    circuit_threshold: int = Field(default=3, ge=1, le=20)
    circuit_cooldown_seconds: float = Field(default=3, ge=0.1, le=120)
    circuit_alert_seconds: float = Field(default=0.5, ge=0, le=120)
    throttle_alert_count: int = Field(default=1, ge=1, le=100)
    throttle_alert_seconds: float = Field(default=0, ge=0, le=120)
    backlog_alert_threshold: int = Field(default=60, ge=1, le=500)
    error_alert_ratio: float = Field(default=0.5, gt=0, le=1)
    error_alert_min_samples: int = Field(default=4, ge=1, le=100)
    error_window_seconds: float = Field(default=15, ge=1, le=300)
    queue_limit: int = Field(default=200, ge=1, le=500)
    auto_resolve: bool = False

    @model_validator(mode="after")
    def validate_delays(self) -> Self:
        if self.base_delay_seconds > self.max_delay_seconds:
            raise ValueError("Max delay must be at least the base delay")
        return self


class Workload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_count: int = Field(default=100, ge=0, le=500)
    config: SimulationConfig = Field(default_factory=SimulationConfig)
    idempotency_key: SyntheticKey | None = None

    @model_validator(mode="after")
    def validate_count(self) -> Self:
        if self.request_count > self.config.queue_limit:
            raise ValueError("Request count exceeds the run queue limit")
        return self


class RunCreate(Workload):
    mode: ProcessingMode = ProcessingMode.RESILIENT


class ProcessingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    enabled: bool = True
    concurrency: int = Field(default=3, ge=1, le=12)
    outbound_capacity: int = Field(default=8, ge=1, le=60)
    outbound_window_seconds: float = Field(default=1, ge=0.1, le=60)


class ResetConfirmation(BaseModel):
    confirmation: Literal["RESET"]
