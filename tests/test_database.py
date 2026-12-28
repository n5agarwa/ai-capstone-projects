from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, StatementError

from app.models import ApiRequest, Incident, IncidentEvent, RequestAttempt, SimulationRun
from app.models.incident import IncidentEventKind, IncidentStatus, Severity
from app.models.simulation import ErrorCategory, ProcessingMode, RequestStatus, RunStatus
from app.repositories.database import Database


def make_run(mode: ProcessingMode = ProcessingMode.RESILIENT) -> SimulationRun:
    return SimulationRun(mode=mode, configuration={"request_threshold": 5})


def test_incident_and_timeline_persist_across_reconnect(database: Database) -> None:
    plus_two_hours = timezone(timedelta(hours=2))
    created = datetime(2025, 1, 1, 12, tzinfo=plus_two_hours)
    incident = Incident(
        title="Synthetic service throttling",
        description="The mock upstream returned HTTP 429 during a burst.",
        severity=Severity.HIGH,
        created_at=created,
        events=[
            IncidentEvent(
                kind=IncidentEventKind.THROTTLING_DETECTED,
                message="A second request was rate limited.",
                created_at=created + timedelta(seconds=1),
            ),
            IncidentEvent(kind=IncidentEventKind.CREATED, message="Opened.", created_at=created),
        ],
    )
    with database.sessions.begin() as session:
        session.add(incident)

    incident_id = incident.id
    database.dispose()
    database.initialize()
    with database.sessions() as session:
        record = session.get_one(Incident, incident_id)
        assert record.status is IncidentStatus.OPEN
        assert record.severity is Severity.HIGH
        assert record.created_at == datetime(2025, 1, 1, 10, tzinfo=UTC)
        assert record.created_at.tzinfo is UTC
        assert [event.kind for event in record.events] == [
            IncidentEventKind.CREATED,
            IncidentEventKind.THROTTLING_DETECTED,
        ]
        assert record.events[0].incident_id == incident_id


def test_resolved_incident_persists_root_cause_and_resolution(database: Database) -> None:
    with database.sessions.begin() as session:
        incident = Incident(
            title="Throttling", description="A burst exceeded capacity.", severity=Severity.HIGH
        )
        session.add(incident)

    with database.sessions.begin() as session:
        record = session.get_one(Incident, incident.id)
        record.status = IncidentStatus.RESOLVED
        record.root_cause = "Synthetic threshold exceeded."
        record.resolution = "Resumed processing after cooldown."
        record.resolved_at = datetime.now(UTC)

    with database.sessions() as session:
        record = session.get_one(Incident, incident.id)
        assert record.status is IncidentStatus.RESOLVED
        assert record.root_cause == "Synthetic threshold exceeded."
        assert record.resolution == "Resumed processing after cooldown."
        assert record.resolved_at is not None
        assert record.resolved_at.tzinfo is UTC


def test_resolved_incident_requires_resolution_and_timestamp(database: Database) -> None:
    with (
        pytest.raises(IntegrityError, match="ck_incidents_resolution_state"),
        database.sessions.begin() as session,
    ):
        session.add(
            Incident(
                title="Incomplete closure",
                description="Synthetic incident.",
                severity=Severity.MEDIUM,
                status=IncidentStatus.RESOLVED,
            )
        )
    with database.sessions() as session:
        assert session.scalars(select(Incident)).all() == []


def test_naive_timestamps_are_rejected(database: Database) -> None:
    with (
        pytest.raises(StatementError, match="timestamps require a timezone"),
        database.sessions.begin() as session,
    ):
        run = make_run()
        run.created_at = datetime(2025, 1, 1, 12)
        session.add(run)


def test_run_tracks_queue_and_attempt_outcomes_separately(database: Database) -> None:
    run = make_run()
    request = ApiRequest(idempotency_key="demo-1", endpoint="inventory", run=run)
    with database.sessions.begin() as session:
        session.add_all(
            [
                request,
                Incident(
                    title="Upstream throttled",
                    description="Synthetic burst.",
                    severity=Severity.HIGH,
                    run=run,
                ),
            ]
        )

    with database.sessions.begin() as session:
        record = session.get_one(ApiRequest, request.id)
        assert record.status is RequestStatus.QUEUED
        assert record.next_attempt_at is not None
        assert record.run.status is RunStatus.PENDING
        assert record.run.configuration == {"request_threshold": 5}
        assert isinstance(record.correlation_id, UUID)
        record.attempts = [
            RequestAttempt(number=2, duration_ms=19, http_status=200),
            RequestAttempt(
                number=1,
                duration_ms=7,
                http_status=429,
                error_category=ErrorCategory.RATE_LIMITED,
                retry_after_seconds=2,
            ),
        ]
        record.status = RequestStatus.SUCCEEDED
        record.next_attempt_at = None
        record.completed_at = datetime.now(UTC)

    with database.sessions() as session:
        record = session.get_one(ApiRequest, request.id)
        incident = session.scalars(select(Incident).where(Incident.run_id == run.id)).one()
        assert record.status is RequestStatus.SUCCEEDED
        assert record.correlation_id == request.correlation_id
        assert record.next_attempt_at is None
        assert record.run.id == incident.run_id
        assert [attempt.http_status for attempt in record.attempts] == [429, 200]
        assert record.attempts[0].error_category is ErrorCategory.RATE_LIMITED
        assert record.attempts[0].retry_after_seconds == 2


def test_request_idempotency_key_is_unique_within_run(database: Database) -> None:
    resilient_run = make_run()
    naive_run = make_run(ProcessingMode.NAIVE)
    with database.sessions.begin() as session:
        session.add_all(
            [
                ApiRequest(idempotency_key="same-key", endpoint="inventory", run=resilient_run),
                ApiRequest(idempotency_key="same-key", endpoint="inventory", run=naive_run),
            ]
        )

    with (
        pytest.raises(IntegrityError, match="UNIQUE constraint"),
        database.sessions.begin() as session,
    ):
        session.add(
            ApiRequest(run_id=resilient_run.id, idempotency_key="same-key", endpoint="inventory")
        )

    with database.sessions() as session:
        assert len(session.scalars(select(ApiRequest)).all()) == 2


def test_simulation_submission_key_is_unique(database: Database) -> None:
    first_run, repeated_run = make_run(), make_run()
    first_run.submission_key = repeated_run.submission_key = "same-launch"
    with database.sessions.begin() as session:
        session.add(first_run)

    with (
        pytest.raises(IntegrityError, match=r"simulation_runs\.submission_key"),
        database.sessions.begin() as session,
    ):
        session.add(repeated_run)


def test_attempt_numbers_are_unique_within_a_request(database: Database) -> None:
    request = ApiRequest(idempotency_key="request-1", endpoint="inventory", run=make_run())
    with database.sessions.begin() as session:
        session.add(RequestAttempt(request=request, number=1, duration_ms=7, http_status=500))

    with (
        pytest.raises(IntegrityError, match="UNIQUE constraint"),
        database.sessions.begin() as session,
    ):
        session.add(RequestAttempt(request_id=request.id, number=1, duration_ms=9, http_status=200))


def test_foreign_keys_are_enforced_on_multiple_connections(database: Database) -> None:
    with database.engine.connect() as first, database.engine.connect() as second:
        assert first.scalar(text("PRAGMA foreign_keys")) == 1
        assert second.scalar(text("PRAGMA foreign_keys")) == 1

    with (
        pytest.raises(IntegrityError, match="FOREIGN KEY constraint"),
        database.sessions.begin() as session,
    ):
        session.add(RequestAttempt(request_id=999, number=1, duration_ms=10, http_status=503))
