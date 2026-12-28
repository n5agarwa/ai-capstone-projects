from sqlalchemy import inspect
from sqlalchemy.engine import Connection

from app.models import ApiRequest, Base, Incident, SimulationRun

SCHEMA_VERSION = 2


def initialize_schema(connection: Connection) -> None:
    # SQLite's legacy transaction mode does not make DDL transactional by default.
    connection.exec_driver_sql("BEGIN IMMEDIATE")
    version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
    if version > SCHEMA_VERSION:
        raise RuntimeError(f"Database schema version {version} is newer than this application")
    if version == SCHEMA_VERSION:
        return

    if version == 0 and inspect(connection).has_table("incidents"):
        _upgrade_phase_one(connection)
    if inspect(connection).has_table("simulation_runs"):
        _upgrade_phase_two(connection)
    Base.metadata.create_all(connection)
    connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _upgrade_phase_one(connection: Connection) -> None:
    connection.exec_driver_sql(
        "ALTER TABLE incidents ADD COLUMN affected_service VARCHAR(120) COLLATE NOCASE "
        "NOT NULL DEFAULT 'Unspecified'"
    )
    connection.exec_driver_sql("ALTER TABLE incidents ADD COLUMN error_category VARCHAR(80)")
    connection.exec_driver_sql("ALTER TABLE incidents ADD COLUMN assigned_engineer VARCHAR(120)")
    connection.exec_driver_sql("ALTER TABLE incidents ADD COLUMN deleted_at DATETIME")
    for index in Incident.__table__.indexes:
        index.create(connection, checkfirst=True)


def _upgrade_phase_two(connection: Connection) -> None:
    additions = {
        "simulation_runs": (
            "managed BOOLEAN NOT NULL DEFAULT 0",
            "comparison_id VARCHAR(36)",
            "requested_count INTEGER NOT NULL DEFAULT 0",
            "cooldown_until DATETIME",
            "first_throttled_at DATETIME",
            "last_throttled_at DATETIME",
            "circuit_state VARCHAR(9) NOT NULL DEFAULT 'closed'",
            "circuit_failures INTEGER NOT NULL DEFAULT 0",
            "circuit_opened_at DATETIME",
            "circuit_until DATETIME",
        ),
        "api_requests": (
            "request_uid VARCHAR(36)",
            "payload_metadata JSON",
            "state VARCHAR(15)",
            "attempt_count INTEGER NOT NULL DEFAULT 0",
            "max_attempts INTEGER NOT NULL DEFAULT 1",
            "last_attempt_at DATETIME",
            "lease_token VARCHAR(36)",
            "lease_expires_at DATETIME",
            "last_error VARCHAR(40)",
            "response_status INTEGER",
        ),
        "request_attempts": (
            "finished_at DATETIME",
            "result_state VARCHAR(15)",
            "error_code VARCHAR(40)",
            "retry_delay_ms INTEGER",
            "circuit_state VARCHAR(9)",
            "replayed BOOLEAN NOT NULL DEFAULT 0",
        ),
    }
    for table, definitions in additions.items():
        for definition in definitions:
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {definition}")
    for model_table in (SimulationRun.__table__, ApiRequest.__table__):
        for index in model_table.indexes:
            index.create(connection, checkfirst=True)
