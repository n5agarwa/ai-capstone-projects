from datetime import datetime, timedelta

from app.models import SimulationRun
from app.models.simulation import CircuitState, ErrorCategory
from app.schemas.reliability import SimulationConfig
from app.services.retry import Outcome


def permits_claim(run: SimulationRun, now: datetime, processing: int) -> bool:
    if run.cooldown_until is not None and run.cooldown_until > now:
        return False
    if run.circuit_state == CircuitState.OPEN:
        if processing or run.circuit_until is None or run.circuit_until > now:
            return False
        run.circuit_state = CircuitState.HALF_OPEN
    return run.circuit_state != CircuitState.HALF_OPEN or processing == 0


def record_outcome(
    run: SimulationRun, outcome: Outcome, probe: bool, now: datetime, config: SimulationConfig
) -> None:
    if outcome.category == ErrorCategory.RATE_LIMITED or run.circuit_state == CircuitState.OPEN:
        return
    if run.circuit_state == CircuitState.HALF_OPEN and not probe:
        return
    if outcome.category is None:
        run.circuit_state = CircuitState.CLOSED
        run.circuit_failures = 0
        run.circuit_opened_at = run.circuit_until = None
        return
    if outcome.retryable:
        run.circuit_failures += 1
    if probe or run.circuit_failures >= config.circuit_threshold:
        run.circuit_state = CircuitState.OPEN
        run.circuit_opened_at = run.circuit_opened_at or now
        run.circuit_until = now + timedelta(seconds=config.circuit_cooldown_seconds)
