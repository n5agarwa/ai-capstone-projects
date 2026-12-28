from dataclasses import dataclass
from datetime import datetime

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models import ApiRequest as Job
from app.models import RequestAttempt as Attempt
from app.models import SimulationRun as Run
from app.models.simulation import JobState, ProcessingMode, RunStatus
from app.repositories.queue import UNFINISHED
from app.services.observations import Observations


class Filters(BaseModel):
    mode: ProcessingMode | None = None
    status: RunStatus | None = None
    run_id: int | None = Field(None, ge=1, le=2**63 - 1)
    error: str = Field("", max_length=40)
    page: int = Field(1, ge=1, le=10000)
    dead_page: int = Field(1, ge=1, le=10000)
    size: int = Field(10, ge=1, le=25)

    @field_validator("mode", "status", "run_id", mode="before")
    @classmethod
    def empty_filter(cls, value):
        return None if value == "" else value


@dataclass
class Trend:
    id: int
    created_at: datetime
    mode: ProcessingMode
    status: RunStatus
    submitted: int
    successful: int
    failed: int
    dead_letter: int
    backlog: int
    samples: int
    p50_ms: int | None
    p95_ms: int | None
    p99_ms: int | None


@dataclass
class DeadLetter:
    id: int
    run_id: int
    endpoint: str
    completed_at: datetime | None
    attempt_count: int
    last_error: str | None
    response_status: int | None


@dataclass
class Point:
    at: datetime
    backlog: int


@dataclass
class History:
    runs: list[Trend]
    more_runs: bool
    timeline_run_id: int | None
    timeline: list[Point]
    dead_letters: list[DeadLetter]
    more_dead: bool


def trends(session: Session, runs: list[Run]) -> list[Trend]:
    ids = [run.id for run in runs]
    counts = session.execute(
        select(
            Job.run_id,
            func.count(),
            *(
                func.count().filter(Job.state == state)
                for state in (JobState.COMPLETED, JobState.FAILED, JobState.DEAD_LETTER)
            ),
            func.count().filter(Job.state.in_(UNFINISHED)),
        )
        .where(Job.run_id.in_(ids))
        .group_by(Job.run_id)
    )
    totals = {row[0]: row[1:] for row in counts}
    ranked = (
        select(
            Job.run_id,
            Attempt.duration_ms,
            func.row_number()
            .over(partition_by=Job.run_id, order_by=Attempt.duration_ms)
            .label("pos"),
            func.count().over(partition_by=Job.run_id).label("n"),
        )
        .join_from(Job, Attempt)
        .where(
            Job.run_id.in_(ids),
            Attempt.finished_at.is_not(None),
            Attempt.error_code.is_distinct_from("lease_expired"),
        )
        .subquery()
    )
    c = ranked.c
    # First ordered value whose cumulative share reaches each percentile.
    latency = session.execute(
        select(
            c.run_id,
            func.max(c.n),
            *(func.min(c.duration_ms).filter(c.pos * 100 >= c.n * p) for p in (50, 95, 99)),
        ).group_by(c.run_id)
    )
    stats = {row[0]: row[1:] for row in latency}
    return [
        Trend(
            r.id,
            r.created_at,
            r.mode,
            r.status,
            *totals.get(r.id, (0,) * 5),
            *stats.get(r.id, (0, None, None, None)),
        )
        for r in runs
    ]


def timeline(session: Session, run: Run, now: datetime) -> list[Point]:
    start = run.created_at
    span = max(start, run.completed_at or now) - start
    times = sorted({start + span * i / 10 for i in range(11)})
    counts = session.execute(
        select(
            *(
                func.count().filter(
                    Job.submitted_at <= t, or_(Job.completed_at.is_(None), Job.completed_at > t)
                )
                for t in times
            )
        ).where(Job.run_id == run.id)
    ).one()
    return [Point(t, n) for t, n in zip(times, counts, strict=True)]


def history(observations: Observations, filters: Filters) -> History:
    where = [Run.managed.is_(True)]
    if filters.mode:
        where.append(Run.mode == filters.mode)
    if filters.status:
        where.append(Run.status == filters.status)
    if filters.run_id:
        where.append(Run.id == filters.run_id)
    size = filters.size
    with observations.database.transaction() as session:
        rows = session.scalars(
            select(Run)
            .where(*where)
            .order_by(Run.id.desc())
            .offset((filters.page - 1) * size)
            .limit(size + 1)
        ).all()
        dead = (
            select(
                Job.id,
                Job.run_id,
                Job.endpoint,
                Job.completed_at,
                Job.attempt_count,
                Job.last_error,
                Job.response_status,
            )
            .join(Run)
            .where(*where, Job.state == JobState.DEAD_LETTER)
        )
        if filters.error:
            dead = dead.where(Job.last_error == filters.error)
        jobs = session.execute(
            dead.order_by(Job.id.desc()).offset((filters.dead_page - 1) * size).limit(size + 1)
        ).all()
        return History(
            trends(session, rows[:size]) if rows else [],
            len(rows) > size and filters.page < 10000,
            rows[0].id if rows else None,
            timeline(session, rows[0], observations.clock.now()) if rows else [],
            [DeadLetter(*job) for job in jobs[:size]],
            len(jobs) > size and filters.dead_page < 10000,
        )
