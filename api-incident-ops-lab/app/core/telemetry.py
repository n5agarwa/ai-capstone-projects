import json
import logging
from datetime import UTC, datetime

logger = logging.getLogger("incident_lab.recovery")
logger.setLevel(logging.INFO)
logger.propagate = False
handler = logging.StreamHandler()
handler.setFormatter(logging.Formatter("%(message)s"))
logger.addHandler(handler)


def emit(event: str, **metadata: str | int | float | bool | None) -> None:
    logger.info(
        json.dumps({"timestamp": datetime.now(UTC).isoformat(), "event": event, **metadata})
    )
