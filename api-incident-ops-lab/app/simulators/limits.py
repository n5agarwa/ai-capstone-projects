from collections import deque


class SlidingWindow:
    def __init__(self, retention_seconds: float = 60) -> None:
        self.timestamps: deque[float] = deque()
        self.retention_seconds = retention_seconds

    def remaining(self, now: float, capacity: int, seconds: float) -> tuple[int, float]:
        while self.timestamps and self.timestamps[0] <= now - self.retention_seconds:
            self.timestamps.popleft()
        recent = [stamp for stamp in self.timestamps if stamp > now - seconds]
        delay = max(0.0, recent[-capacity] + seconds - now) if len(recent) >= capacity else 0.0
        return max(0, capacity - len(recent)), delay

    def record(self, now: float) -> None:
        self.timestamps.append(now)
