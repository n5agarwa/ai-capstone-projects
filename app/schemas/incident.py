from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from app.models.incident import IncidentEventKind, IncidentStatus, Severity

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)
]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Category = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class IncidentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title
    description: Description
    severity: Severity
    affected_service: ShortText
    error_category: Category | None = None
    assigned_engineer: ShortText | None = None
    root_cause: Description | None = None
    resolution: Description | None = None


class IncidentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: Title | None = None
    description: Description | None = None
    severity: Severity | None = None
    affected_service: ShortText | None = None
    error_category: Category | None = None
    assigned_engineer: ShortText | None = None
    root_cause: Description | None = None
    resolution: Description | None = None
    status: IncidentStatus | None = None
    status_reason: Reason | None = None

    @field_validator("title", "description", "severity", "affected_service", "status")
    @classmethod
    def required_when_supplied(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("This field cannot be null")
        return value


class IncidentSort(StrEnum):
    CREATED_AT = "created_at"
    SEVERITY = "severity"


class SortOrder(StrEnum):
    ASC = "asc"
    DESC = "desc"


class IncidentFilters(BaseModel):
    q: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    status: IncidentStatus | None = None
    severity: Severity | None = None
    affected_service: ShortText | None = None
    date_from: date | None = Field(default=None, description="First UTC calendar date, inclusive")
    date_to: date | None = Field(default=None, description="Last UTC calendar date, inclusive")
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=20, ge=1, le=100)
    sort_by: IncidentSort = IncidentSort.CREATED_AT
    sort_order: SortOrder = SortOrder.DESC

    @model_validator(mode="after")
    def valid_date_range(self) -> Self:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("Start date must be on or before the end date")
        return self


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    description: str
    severity: Severity
    status: IncidentStatus
    affected_service: str
    error_category: str | None
    assigned_engineer: str | None
    root_cause: str | None
    resolution: str | None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class IncidentHistoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    incident_id: int
    previous_status: IncidentStatus
    new_status: IncidentStatus
    reason: str
    created_at: datetime


class IncidentEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: IncidentEventKind
    message: str
    created_at: datetime


class IncidentDetail(IncidentRead):
    events: list[IncidentEventRead]
    history: list[IncidentHistoryRead]


class IncidentPage(BaseModel):
    items: list[IncidentRead]
    page: int
    page_size: int
    total: int
