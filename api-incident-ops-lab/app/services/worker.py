import asyncio
from collections.abc import Callable
from random import random

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.core.clock import Clock
from app.core.telemetry import emit
from app.models.simulation import ProcessingMode
from app.repositories.queue import Claim, Queue
from app.services.retry import Outcome, retry_after
from app.simulators.limits import SlidingWindow

NAIVE_CONCURRENCY = 24


class RecoveryWorker:
    def __init__(
        self,
        queue: Queue,
        client: httpx.AsyncClient,
        clock: Clock,
        *,
        jitter: Callable[[], float] = random,
        monitor: Callable[[], None] | None = None,
    ) -> None:
        self.queue = queue
        self.client = client
        self.clock = clock
        self.jitter = jitter
        self.monitor = monitor
        self.monitor_at = 0.0
        self.budget = SlidingWindow()
        self.tasks: dict[asyncio.Task[None], Claim] = {}
        self.stop = asyncio.Event()
        self.last_run = 0

    async def serve(self) -> None:
        while not self.stop.is_set():
            try:
                await self.tick()
            except SQLAlchemyError as exc:
                emit("worker_storage_error", error_type=type(exc).__name__)
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=0.12)
            except TimeoutError:
                pass

    async def drain(self) -> None:
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)

    async def tick(self) -> None:
        for job in await asyncio.to_thread(self.queue.recover_expired):
            emit(
                "lease_recovered",
                request_id=job.request_id,
                run_id=job.run_id,
                correlation_id=job.correlation_id,
                attempt=job.attempt,
                state=job.state,
                circuit_state=job.circuit,
            )
        if self.monitor is not None and self.clock.monotonic() >= self.monitor_at:
            self.monitor_at = self.clock.monotonic() + 0.5
            await asyncio.to_thread(self.monitor)
        settings = await asyncio.to_thread(self.queue.config)
        if not settings.enabled or self.stop.is_set():
            return
        runs = await asyncio.to_thread(self.queue.runnable)
        runs.sort(key=lambda pair: (pair[0] <= self.last_run, pair[0]))
        while runs:
            claimed = []
            for run_id, mode in runs:
                active = sum(claim.mode == mode for claim in self.tasks.values())
                if mode == ProcessingMode.NAIVE:
                    if active >= NAIVE_CONCURRENCY:
                        continue
                else:
                    remaining, _ = self.budget.remaining(
                        self.clock.monotonic(),
                        settings.outbound_capacity,
                        settings.outbound_window_seconds,
                    )
                    if not remaining or active >= settings.concurrency:
                        continue
                job = await asyncio.to_thread(self.queue.claim, run_id)
                if job is None:
                    continue
                if mode == ProcessingMode.RESILIENT:
                    self.budget.record(self.clock.monotonic())
                self.last_run = run_id
                claimed.append((run_id, mode))
                task = asyncio.create_task(self._process(job))
                self.tasks[task] = job
                task.add_done_callback(self._done)
            runs = claimed

    def _done(self, task: asyncio.Task[None]) -> None:
        job = self.tasks.pop(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            emit(
                "worker_attempt_interrupted",
                request_id=job.id,
                run_id=job.run_id,
                correlation_id=job.correlation_id,
                error_type=type(error).__name__,
            )

    async def _process(self, job: Claim) -> None:
        emit(
            "job_claimed",
            request_id=job.id,
            run_id=job.run_id,
            correlation_id=job.correlation_id,
            attempt=job.attempt,
            previous_state=job.previous,
            state="processing",
            circuit_state=job.circuit,
        )
        outcome = await self._send(job)
        change = await asyncio.to_thread(self.queue.finish, job, outcome, self.jitter)
        if change is not None:
            emit(
                "attempt_finished",
                request_id=job.id,
                run_id=job.run_id,
                correlation_id=job.correlation_id,
                attempt=job.attempt,
                response_status=outcome.status,
                retry_delay_ms=change.retry_delay_ms,
                circuit_state=change.circuit,
                previous_state="processing",
                state=change.state,
                error_code=outcome.error_code,
                downstream_replay=outcome.replayed,
            )

    async def _send(self, job: Claim) -> Outcome:
        started = self.clock.monotonic()
        call = asyncio.create_task(
            self.client.post(
                "/mock/external-api/submit",
                json=job.body.model_dump(mode="json"),
                headers={
                    "X-Simulation-Run": str(job.run_id),
                    "X-Correlation-ID": job.correlation_id,
                },
            )
        )
        deadline = asyncio.create_task(self.clock.sleep(job.config.timeout_ms / 1000))
        try:
            completed, _ = await asyncio.wait((call, deadline), return_when=asyncio.FIRST_COMPLETED)
            elapsed = max(0, round((self.clock.monotonic() - started) * 1000))
            if call not in completed:
                return Outcome(None, elapsed)
            response = call.result()
            return Outcome(
                response.status_code,
                elapsed,
                retry_after(response.headers.get("Retry-After"), self.clock.now()),
                response.headers.get("Idempotency-Replayed") == "true",
            )
        except httpx.TransportError:
            return Outcome(None, max(0, round((self.clock.monotonic() - started) * 1000)))
        finally:
            for task in (call, deadline):
                if not task.done():
                    task.cancel()
            await asyncio.gather(call, deadline, return_exceptions=True)
