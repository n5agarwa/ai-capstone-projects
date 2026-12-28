from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.telemetry import emit
from app.models import (
    ApiRequest,
    Incident,
    IncidentEvent,
    RecoveryAlert,
    RequestAttempt,
    SimulationRun,
)
from app.models.incident import IncidentEventKind, IncidentStatus, Severity
from app.models.simulation import CircuitState, JobState, ProcessingMode
from app.repositories.database import Database
from app.schemas.incident import IncidentCreate, IncidentUpdate
from app.schemas.reliability import SimulationConfig
from app.services.incidents import IncidentService
from app.services.observations import RunMetrics, measure

CONDITIONS = {
    "rate_limited": "Upstream throttling",
    "error_rate": "Elevated upstream error rate",
    "circuit_open": "Upstream circuit remains open",
    "backlog": "Synthetic queue backlog",
}


class AlertMonitor:
    def __init__(self, database: Database, clock: Clock) -> None:
        self.database = database
        self.clock = clock

    def refresh(self) -> None:
        now = self.clock.now()
        candidates = (
            select(SimulationRun.id)
            .where(
                SimulationRun.managed.is_(True),
                SimulationRun.mode == ProcessingMode.RESILIENT,
                (
                    SimulationRun.completed_at.is_(None)
                    | (SimulationRun.completed_at >= now - timedelta(minutes=5))
                ),
            )
            .order_by(SimulationRun.id.desc())
            .limit(30)
        )
        with self.database.transaction() as session:
            ids = list(session.scalars(candidates))
        for run_id in ids:
            with self.database.transaction(write=True) as session:
                run = session.get(SimulationRun, run_id)
                if run is None:
                    continue
                notifications = self._inspect(session, run, now)
            for event, condition, incident_id in notifications:
                emit(event, run_id=run_id, condition=condition, incident_id=incident_id)

    def _inspect(
        self,
        session: Session,
        run: SimulationRun,
        now: datetime,
    ) -> list[tuple[str, str, int]]:
        config = SimulationConfig.model_validate(run.configuration)
        metrics = measure(session, run, now)
        failures, total = session.execute(
            select(
                func.count().filter(RequestAttempt.error_code.is_not(None)),
                func.count(),
            )
            .select_from(RequestAttempt)
            .join(ApiRequest)
            .where(
                ApiRequest.run_id == run.id,
                RequestAttempt.finished_at >= now - timedelta(seconds=config.error_window_seconds),
                RequestAttempt.http_status.is_distinct_from(429),
                RequestAttempt.error_code.is_distinct_from("lease_expired"),
            )
        ).one()
        throttle_end = run.last_throttled_at
        if throttle_end is not None and run.cooldown_until is not None:
            throttle_end = max(throttle_end, min(now, run.cooldown_until))
        conditions = {
            "rate_limited": bool(
                run.first_throttled_at
                and throttle_end
                and metrics.rate_limited >= config.throttle_alert_count
                and (throttle_end - run.first_throttled_at).total_seconds()
                >= config.throttle_alert_seconds
            ),
            "error_rate": total >= config.error_alert_min_samples
            and failures / max(total, 1) >= config.error_alert_ratio,
            "circuit_open": bool(
                run.circuit_state == CircuitState.OPEN
                and run.circuit_opened_at
                and (now - run.circuit_opened_at).total_seconds() >= config.circuit_alert_seconds
            ),
            "backlog": metrics.queued >= config.backlog_alert_threshold,
        }
        alerts = {
            alert.condition: alert
            for alert in session.scalars(
                select(RecoveryAlert).where(RecoveryAlert.run_id == run.id)
            )
        }
        notifications = []
        for condition, observed in conditions.items():
            if observed and condition not in alerts:
                detected = now
                if condition == "rate_limited" and run.first_throttled_at and run.last_throttled_at:
                    detected = max(
                        run.first_throttled_at + timedelta(seconds=config.throttle_alert_seconds),
                        run.last_throttled_at,
                    )
                alert = self._create(session, run.id, condition, metrics, detected)
                alerts[condition] = alert
                notifications.append(("incident_detected", condition, alert.incident_id))
        for condition, alert in alerts.items():
            if alert.recovered_at is not None:
                continue
            incident = session.get_one(Incident, alert.incident_id)
            if incident.deleted_at is not None:
                continue
            recent_progress = (
                select(RequestAttempt.id)
                .join(ApiRequest)
                .where(
                    ApiRequest.run_id == run.id,
                    ((RequestAttempt.number > 1) & (RequestAttempt.started_at >= alert.detected_at))
                    | (
                        (RequestAttempt.http_status == 200)
                        & (RequestAttempt.finished_at >= alert.detected_at)
                    ),
                )
                .limit(1)
            )
            if alert.recovery_started_at is None and session.scalar(recent_progress) is not None:
                alert.recovery_started_at = now
                incident.events.append(
                    IncidentEvent(
                        kind=IncidentEventKind.RECOVERY_STARTED,
                        message=(
                            f"Recovery observed. Queue: {metrics.queued}. "
                            f"Retries: {metrics.retries}."
                        ),
                        created_at=now,
                    )
                )
                incident.updated_at = now
            if self._recover(
                session, run, alert, incident, metrics, config, now, conditions["error_rate"]
            ):
                notifications.append(("incident_mitigated", condition, incident.id))
        return notifications

    @staticmethod
    def _create(
        session: Session, run_id: int, condition: str, metrics: RunMetrics, now: datetime
    ) -> RecoveryAlert:
        title = CONDITIONS[condition]
        incident = IncidentService.create_record(
            session,
            IncidentCreate(
                title=f"{title} · simulation #{run_id}",
                description=f"{title} detected in synthetic run #{run_id}. At detection: "
                f"{metrics.queued} queued jobs, {metrics.rate_limited} HTTP 429 responses, "
                f"{metrics.server_errors} HTTP 500/503 responses and {metrics.retries} retries.",
                severity=Severity.HIGH
                if condition in {"circuit_open", "error_rate"}
                else Severity.MEDIUM,
                affected_service="synthetic-external-api",
                error_category=condition,
            ),
            now,
        )
        IncidentService.apply_update(
            incident,
            IncidentUpdate(
                status=IncidentStatus.INVESTIGATING,
                status_reason="The recovery worker detected the condition.",
            ),
            now,
        )
        incident.events.append(
            IncidentEvent(
                kind=IncidentEventKind.THROTTLING_DETECTED
                if condition == "rate_limited"
                else IncidentEventKind.NOTE,
                message=f"Detected {condition.replace('_', ' ')}. Queue depth: {metrics.queued}.",
                created_at=now,
            )
        )
        alert = RecoveryAlert(
            run_id=run_id, condition=condition, incident_id=incident.id, detected_at=now
        )
        session.add(alert)
        return alert

    @staticmethod
    def _recover(
        session: Session,
        run: SimulationRun,
        alert: RecoveryAlert,
        incident: Incident,
        metrics: RunMetrics,
        config: SimulationConfig,
        now: datetime,
        high_error_rate: bool,
    ) -> bool:
        if (
            run.completed_at is None
            or run.circuit_state != CircuitState.CLOSED
            or not metrics.successful
            or (run.cooldown_until is not None and run.cooldown_until > now)
            or (alert.condition == "error_rate" and high_error_rate)
        ):
            return False
        evidence_since = max(alert.detected_at, run.last_throttled_at or alert.detected_at)
        if (
            session.scalar(
                select(ApiRequest.id)
                .where(
                    ApiRequest.run_id == run.id,
                    ApiRequest.state == JobState.COMPLETED,
                    ApiRequest.completed_at >= evidence_since,
                )
                .limit(1)
            )
            is None
        ):
            return False
        notes = (
            f"Synthetic queue drained with {metrics.successful} successful requests, "
            f"{metrics.retries} retries, and {metrics.failed} unsuccessful requests. "
            "Circuit closed."
        )
        if incident.status == IncidentStatus.INVESTIGATING:
            IncidentService.apply_update(
                incident,
                IncidentUpdate(
                    status=IncidentStatus.MITIGATED,
                    status_reason="Observed successful recovery after detection.",
                    resolution=incident.resolution or notes,
                ),
                now,
            )
        if (
            config.auto_resolve
            and not metrics.failed
            and incident.status == IncidentStatus.MITIGATED
        ):
            IncidentService.apply_update(
                incident,
                IncidentUpdate(
                    status=IncidentStatus.RESOLVED,
                    status_reason="All synthetic jobs completed successfully.",
                    resolution=incident.resolution or notes,
                ),
                now,
            )
        alert.recovered_at = now
        incident.events.append(
            IncidentEvent(kind=IncidentEventKind.RECOVERY_FINISHED, message=notes, created_at=now)
        )
        incident.updated_at = now
        return True
