import asyncio
import math
from dataclasses import dataclass, field
from threading import Lock

from sqlalchemy import select

from app.core.clock import Clock
from app.models import MockReceipt, SimulationRun
from app.repositories.database import Database
from app.schemas.reliability import Fault, MockConfig, Submission
from app.simulators.limits import SlidingWindow


@dataclass
class MockReply:
    status: int
    data: dict
    headers: dict[str, str] = field(default_factory=dict)
    latency: float = 0


@dataclass
class Scope:
    started: float
    admitted: int = 0
    window: SlidingWindow = field(default_factory=SlidingWindow)


def failure(status: int, code: str, message: str, **kwargs: object) -> MockReply:
    return MockReply(status, {"error": {"code": code, "message": message, "fields": []}}, **kwargs)


class ExternalAPI:
    def __init__(self, database: Database, clock: Clock) -> None:
        self.database = database
        self.clock = clock
        self.scopes: dict[str, Scope] = {}
        self.direct_config = MockConfig()
        self.lock = Lock()

    def configure(self, config: MockConfig) -> None:
        with self.lock:
            self.direct_config = config
            self.scopes.pop("direct", None)

    def forget_runs(self) -> None:
        with self.lock:
            self.scopes = {key: value for key, value in self.scopes.items() if key == "direct"}

    async def submit(self, body: Submission, run_id: int | None = None) -> MockReply:
        reply = await asyncio.to_thread(self._prepare, body, run_id)
        if reply.latency:
            await self.clock.sleep(reply.latency)
        return reply

    def _prepare(self, body: Submission, run_id: int | None) -> MockReply:
        scope = str(run_id) if run_id is not None else "direct"
        identity = body.model_dump(mode="json")
        with self.lock, self.database.transaction(write=True) as session:
            config = self.direct_config
            elapsed = 0.0
            if run_id is not None:
                run = session.get(SimulationRun, run_id)
                if run is None or not run.managed:
                    return failure(404, "run_not_found", "Simulation run was not found.")
                config = MockConfig.model_validate(
                    {
                        key: run.configuration[key]
                        for key in (MockConfig.model_fields.keys() & run.configuration.keys())
                    }
                )
                elapsed = max(
                    0.0, (self.clock.now() - (run.started_at or run.created_at)).total_seconds()
                )

            receipt = session.get(MockReceipt, (scope, body.idempotency_key))
            if receipt is not None:
                if receipt.identity != identity:
                    return failure(
                        409, "idempotency_conflict", "The key identifies another submission."
                    )
                return MockReply(200, receipt.response, {"Idempotency-Replayed": "true"})
            duplicate_id = session.scalar(
                select(MockReceipt.request_uid).where(
                    MockReceipt.scope == scope, MockReceipt.request_uid == str(body.request_id)
                )
            )
            if duplicate_id is not None:
                return failure(
                    409, "request_id_conflict", "The request ID already has a different key."
                )

            now = self.clock.monotonic()
            state = self.scopes.setdefault(scope, Scope(now - elapsed))
            remaining, delay = state.window.remaining(now, config.capacity, config.window_seconds)
            headers = {
                "X-RateLimit-Limit": str(config.capacity),
                "X-RateLimit-Remaining": str(max(0, remaining - 1)),
            }
            if not remaining:
                headers["Retry-After"] = str(max(1, math.ceil(delay)))
                headers["X-RateLimit-Reset-After"] = headers["Retry-After"]
                return failure(
                    429, "rate_limited", "Synthetic upstream capacity exceeded.", headers=headers
                )
            state.window.record(now)
            state.admitted += 1
            if now < state.started + config.outage_seconds:
                return failure(503, "unavailable", "Synthetic outage in progress.", headers=headers)

            fault = config.fault if state.admitted % config.fault_every == 0 else Fault.NONE
            latency = config.latency_ms / 1000
            if fault == Fault.SERVER_ERROR:
                return failure(
                    500,
                    "server_error",
                    "Synthetic upstream error.",
                    headers=headers,
                    latency=latency,
                )
            if fault == Fault.UNAVAILABLE:
                return failure(
                    503,
                    "unavailable",
                    "Synthetic upstream unavailable.",
                    headers=headers,
                    latency=latency,
                )
            if fault == Fault.PERMANENT:
                return failure(
                    config.permanent_status,
                    "permanent_error",
                    "Synthetic request rejected.",
                    headers=headers,
                    latency=latency,
                )
            if fault == Fault.TIMEOUT:
                return failure(
                    504,
                    "timeout",
                    "Synthetic operation timed out.",
                    headers=headers,
                    latency=max(latency, config.timeout_ms / 1000 + 0.1),
                )

            result = {
                "request_id": str(body.request_id),
                "operation_type": body.operation_type.value,
                "status": "accepted",
            }
            session.add(
                MockReceipt(
                    scope=scope,
                    idempotency_key=body.idempotency_key,
                    request_uid=str(body.request_id),
                    identity=identity,
                    response=result,
                    created_at=self.clock.now(),
                )
            )
            if fault == Fault.COMMITTED_TIMEOUT:
                latency = max(latency, config.timeout_ms / 1000 + 0.1)
            return MockReply(200, result, headers, latency)
