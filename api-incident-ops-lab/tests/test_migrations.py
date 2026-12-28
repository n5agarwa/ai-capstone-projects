import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import inspect

from app.core.clock import SystemClock
from app.models import ApiRequest, Incident, RequestAttempt, SimulationRun
from app.models.incident import IncidentEventKind, IncidentStatus
from app.repositories.database import Database
from app.repositories.migrations import SCHEMA_VERSION
from app.schemas.incident import IncidentUpdate
from app.services.history import Filters, history
from app.services.incidents import IncidentService
from app.services.observations import Observations


def test_upgrade_preserves_phase_one_incidents_and_events(tmp_path: Path) -> None:
    path = tmp_path / "phase-one.sqlite3"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript("""
            CREATE TABLE incidents (
                id INTEGER PRIMARY KEY, run_id INTEGER UNIQUE, title VARCHAR(200) NOT NULL,
                description TEXT NOT NULL, severity VARCHAR(8) NOT NULL,
                status VARCHAR(13) NOT NULL, root_cause TEXT, resolution TEXT,
                created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, resolved_at DATETIME
            );
            CREATE INDEX ix_incidents_created_at_id ON incidents (created_at, id);
            CREATE TABLE incident_events (
                id INTEGER PRIMARY KEY, incident_id INTEGER REFERENCES incidents(id),
                kind VARCHAR(19) NOT NULL, message TEXT NOT NULL, created_at DATETIME NOT NULL
            );
            INSERT INTO incidents (id, title, description, severity, status, created_at, updated_at)
            VALUES (42, 'Legacy incident', 'Phase 1 synthetic event', 'high', 'open',
                    '2025-01-02 10:00:00.000000', '2025-01-02 10:00:00.000000');
            INSERT INTO incident_events VALUES (4, 42, 'note', 'Retain this timeline entry.',
                                                '2025-01-02 11:00:00.000000');
        """)

    database = Database(path)
    try:
        database.initialize()
        database.check_readable()
        service = IncidentService(database)
        legacy = service.get(42)
        assert legacy.title == "Legacy incident"
        assert legacy.affected_service == "Unspecified"
        assert legacy.error_category is None
        assert legacy.created_at.isoformat() == "2025-01-02T10:00:00+00:00"
        assert legacy.events[0].id == 4
        assert legacy.events[0].kind == IncidentEventKind.NOTE
        assert legacy.events[0].message == "Retain this timeline entry."
        assert legacy.history == []
        changed = service.update(
            42,
            IncidentUpdate(
                status=IncidentStatus.INVESTIGATING, status_reason="Investigating the legacy issue."
            ),
        )
        assert changed.history[0].previous_status == IncidentStatus.OPEN
        database.initialize()
        assert service.get(42) == changed
        assert {index["name"] for index in inspect(database.engine).get_indexes("incidents")} >= {
            "ix_incidents_created_at_id",
            "ix_incidents_active_state",
            "ix_incidents_active_service",
        }
        with database.engine.connect() as connection:
            assert connection.exec_driver_sql("PRAGMA user_version").scalar_one() == SCHEMA_VERSION
        with database.transaction() as session:
            assert session.get_one(Incident, 42).id == 42
    finally:
        database.dispose()


def test_database_rejects_a_schema_version_from_a_newer_application(tmp_path: Path) -> None:
    database = Database(tmp_path / "future.sqlite3")
    try:
        with database.engine.begin() as connection:
            connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        with pytest.raises(RuntimeError, match="newer than this application"):
            database.initialize()
        assert inspect(database.engine).get_table_names() == []
    finally:
        database.dispose()


def test_upgrade_keeps_phase_two_simulation_rows_unmanaged(tmp_path: Path) -> None:
    path = tmp_path / "phase-two.sqlite3"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript("""
            PRAGMA user_version = 1;
            CREATE TABLE simulation_runs (
                id INTEGER PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL,
                submission_key TEXT,
                configuration JSON NOT NULL, created_at DATETIME NOT NULL, started_at DATETIME,
                completed_at DATETIME
            );
            CREATE TABLE api_requests (
                id INTEGER PRIMARY KEY, run_id INTEGER REFERENCES simulation_runs(id),
                idempotency_key TEXT NOT NULL, correlation_id CHAR(32) NOT NULL,
                endpoint TEXT NOT NULL,
                status TEXT NOT NULL, submitted_at DATETIME NOT NULL, next_attempt_at DATETIME,
                completed_at DATETIME
            );
            CREATE TABLE request_attempts (
                id INTEGER PRIMARY KEY, request_id INTEGER REFERENCES api_requests(id),
                number INTEGER NOT NULL, started_at DATETIME NOT NULL, duration_ms INTEGER NOT NULL,
                http_status INTEGER, error_category TEXT, retry_after_seconds INTEGER
            );
            INSERT INTO simulation_runs VALUES
                (11, 'resilient', 'completed', NULL, '{}', '2025-01-01 10:00:00', NULL, NULL);
            INSERT INTO api_requests VALUES
                (12, 11, 'legacy', '00000000000000000000000000000001', 'inventory', 'succeeded',
                 '2025-01-01 10:00:00', NULL, '2025-01-01 10:00:01');
            INSERT INTO request_attempts VALUES
                (13, 12, 1, '2025-01-01 10:00:00', 20, 200, NULL, NULL);
        """)
    database = Database(path)
    try:
        database.initialize()
        database.initialize()
        database.check_readable()
        with database.transaction() as session:
            run = session.get_one(SimulationRun, 11)
            job = session.get_one(ApiRequest, 12)
            attempt = session.get_one(RequestAttempt, 13)
            assert not run.managed and run.status == "completed"
            assert job.run_id == run.id and job.state is None and job.status == "succeeded"
            assert attempt.request_id == job.id and attempt.http_status == 200
        assert history(Observations(database, SystemClock()), Filters()).runs == []
    finally:
        database.dispose()
