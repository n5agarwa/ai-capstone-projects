import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from random import random

from app.models.simulation import ErrorCategory
from app.schemas.reliability import SimulationConfig


def retry_after(header: str | None, now: datetime) -> int | None:
    if header is None:
        return None
    if header.strip().isascii() and header.strip().isdigit():
        try:
            seconds = int(header)
            available = int((datetime.max.replace(tzinfo=UTC) - now).total_seconds()) - 1
            return min(seconds, max(0, available))
        except ValueError:
            return None
    try:
        date = parsedate_to_datetime(header)
        if date.tzinfo is None:
            date = date.replace(tzinfo=UTC)
        seconds = max(0, math.ceil((date - now).total_seconds()))
        return seconds
    except (TypeError, ValueError, OverflowError):
        return None


def backoff(
    attempt: int,
    config: SimulationConfig,
    minimum: int | None = None,
    jitter: Callable[[], float] = random,
) -> float:
    ceiling = min(config.max_delay_seconds, config.base_delay_seconds * 2 ** max(0, attempt - 1))
    return max(minimum or 0, ceiling * (0.5 + 0.5 * max(0.0, min(1.0, jitter()))))


@dataclass(frozen=True)
class Outcome:
    status: int | None
    duration_ms: int
    retry_after: int | None = None
    replayed: bool = False

    @property
    def category(self) -> ErrorCategory | None:
        if self.status is None or self.status in {408, 504}:
            return ErrorCategory.TIMEOUT
        if 200 <= self.status < 300:
            return None
        if self.status == 429:
            return ErrorCategory.RATE_LIMITED
        if self.status == 503:
            return ErrorCategory.UNAVAILABLE
        if self.status in {500, 502}:
            return ErrorCategory.SERVER_ERROR
        return ErrorCategory.UNEXPECTED_RESPONSE

    @property
    def retryable(self) -> bool:
        return self.category not in {None, ErrorCategory.UNEXPECTED_RESPONSE}

    @property
    def error_code(self) -> str | None:
        if self.category == ErrorCategory.UNEXPECTED_RESPONSE:
            return "permanent_error"
        return self.category.value if self.category else None
