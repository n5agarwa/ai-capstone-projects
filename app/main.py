import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from random import random

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.errors import register_error_handlers
from app.api.health import router as health_router
from app.api.incidents import router as incident_router
from app.api.mock import WORKER_CLIENT
from app.api.mock import router as mock_router
from app.api.reliability import router as reliability_router
from app.core.clock import Clock, SystemClock
from app.core.config import Settings
from app.repositories.database import Database
from app.repositories.queue import Queue
from app.services.alerts import AlertMonitor
from app.services.observations import Observations
from app.services.worker import RecoveryWorker
from app.simulators.external import ExternalAPI
from app.web.incidents import router as dashboard_router
from app.web.reliability import router as reliability_web_router
from app.web.templating import APP_DIRECTORY


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    jitter: Callable[[], float] = random,
) -> FastAPI:
    settings = settings if settings is not None else Settings.from_environment()
    clock = clock if clock is not None else SystemClock()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        database = Database(settings.database_path)
        try:
            database.initialize()
            application.state.database = database
            application.state.external_api = ExternalAPI(database, clock)
            queue = Queue(database, clock)
            transport = httpx.ASGITransport(app=application, client=WORKER_CLIENT)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://incident-lab"
            ) as client:
                monitor = AlertMonitor(database, clock)
                worker = RecoveryWorker(
                    queue, client, clock, jitter=jitter, monitor=monitor.refresh
                )
                application.state.queue = queue
                application.state.recovery_worker = worker
                application.state.observations = Observations(database, clock)
                background = (
                    asyncio.create_task(worker.serve()) if settings.recovery_worker else None
                )
                try:
                    yield
                finally:
                    worker.stop.set()
                    if background is not None:
                        await background
                    await worker.drain()
        finally:
            database.dispose()

    application = FastAPI(
        title="API Incident Management & Reliability Platform",
        version="0.3.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    application.include_router(health_router)
    application.include_router(incident_router)
    application.include_router(mock_router)
    application.include_router(reliability_router)
    application.include_router(dashboard_router)
    application.include_router(reliability_web_router)
    application.mount("/static", StaticFiles(directory=APP_DIRECTORY / "static"), name="static")
    register_error_handlers(application)
    return application


app = create_app()
