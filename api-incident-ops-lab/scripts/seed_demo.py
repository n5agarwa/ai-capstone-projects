from dataclasses import dataclass

from app.core.config import Settings
from app.models.incident import IncidentStatus, Severity
from app.repositories.database import Database
from app.schemas.incident import IncidentCreate, IncidentUpdate
from app.services.incidents import NEXT_STATUS, IncidentService


@dataclass(frozen=True)
class Scenario:
    title: str
    service: str
    severity: Severity
    category: str
    description: str
    status: IncidentStatus
    root_cause: str | None = None
    resolution: str | None = None


SCENARIOS = (
    Scenario(
        "Inventory API timeouts during sync",
        "inventory-api",
        Severity.HIGH,
        "timeout",
        "A synthetic batch exceeded the client deadline while reading inventory snapshots.",
        IncidentStatus.INVESTIGATING,
    ),
    Scenario(
        "Partner simulator rate limit reached",
        "partner-gateway",
        Severity.HIGH,
        "rate_limit",
        "The mock partner returned HTTP 429 during a burst of synthetic catalog requests.",
        IncidentStatus.MITIGATED,
    ),
    Scenario(
        "Synthetic token rejected after rotation",
        "identity-gateway",
        Severity.MEDIUM,
        "authentication",
        "Demo clients received HTTP 401 after a simulated token rotation.",
        IncidentStatus.RESOLVED,
        "The synthetic clients used the previous token version.",
        "Refreshed the demo token and confirmed successful mock authentication.",
    ),
    Scenario(
        "Report queries exceed latency threshold",
        "reporting-db",
        Severity.MEDIUM,
        "database_latency",
        "The synthetic reporting job exceeded its query latency budget.",
        IncidentStatus.INVESTIGATING,
    ),
    Scenario(
        "Catalog upstream returns HTTP 503",
        "catalog-api",
        Severity.CRITICAL,
        "unavailability",
        "The demo upstream is unavailable for all synthetic catalog requests.",
        IncidentStatus.OPEN,
    ),
    Scenario(
        "Worker memory exceeds warning threshold",
        "job-worker",
        Severity.LOW,
        "memory_pressure",
        "A synthetic worker crossed its configured memory budget during a lab replay.",
        IncidentStatus.OPEN,
    ),
)

STATUS_REASONS = {
    IncidentStatus.INVESTIGATING: "Reproduced the synthetic symptom and started diagnosis.",
    IncidentStatus.MITIGATED: "Applied a temporary mitigation and monitored the demo workload.",
    IncidentStatus.RESOLVED: "Confirmed the synthetic service recovered and documented the fix.",
}


def seed_demo(database: Database) -> int:
    service = IncidentService(database)
    for scenario in SCENARIOS:
        incident = service.create(
            IncidentCreate(
                title=scenario.title,
                description=scenario.description,
                severity=scenario.severity,
                affected_service=scenario.service,
                error_category=scenario.category,
                assigned_engineer="Demo on-call",
                root_cause=scenario.root_cause,
            )
        )
        while incident.status != scenario.status:
            target = NEXT_STATUS[incident.status]
            updates = {"status": target, "status_reason": STATUS_REASONS[target]}
            if target == IncidentStatus.RESOLVED:
                updates["resolution"] = scenario.resolution
            incident = service.update(incident.id, IncidentUpdate.model_validate(updates))
    return len(SCENARIOS)


def main() -> None:
    database = Database(Settings.from_environment().database_path)
    try:
        database.initialize()
        count = seed_demo(database)
        print(f"Created {count} synthetic incidents in {database.path}")
    finally:
        database.dispose()


if __name__ == "__main__":
    main()
