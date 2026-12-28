import os
from pathlib import Path
from typing import Self

from pydantic import BaseModel


class Settings(BaseModel):
    database_path: Path = Path("data/incident-reliability.sqlite3")
    recovery_worker: bool = True

    @classmethod
    def from_environment(cls) -> Self:
        database_path = os.environ.get("INCIDENT_DATABASE_PATH")
        return cls(database_path=Path(database_path)) if database_path else cls()
