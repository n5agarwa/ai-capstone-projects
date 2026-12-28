from app.repositories.database import Database
from app.schemas.incident import IncidentFilters
from app.services.incidents import IncidentService
from scripts.seed_demo import seed_demo


def test_opt_in_demo_seed_produces_six_synthetic_categories(database: Database) -> None:
    service = IncidentService(database)
    assert service.list(IncidentFilters()).total == 0
    assert seed_demo(database) == 6
    incidents = service.list(IncidentFilters())
    assert incidents.total == 6
    assert {incident.error_category for incident in incidents.items} == {
        "timeout",
        "rate_limit",
        "authentication",
        "database_latency",
        "unavailability",
        "memory_pressure",
    }
    stats = service.dashboard(IncidentFilters())
    assert (stats.open, stats.critical, stats.resolved) == (2, 1, 1)
    resolved = next(incident for incident in incidents.items if incident.status == "resolved")
    assert len(service.get(resolved.id).history) == 3
