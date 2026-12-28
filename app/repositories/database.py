from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from sqlite3 import Connection

from sqlalchemy import URL, create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base
from app.repositories.migrations import initialize_schema


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self.engine = create_engine(URL.create("sqlite+pysqlite", database=str(self.path)))
        event.listen(self.engine, "connect", self._enable_foreign_keys)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    @staticmethod
    def _enable_foreign_keys(connection: Connection, _record: object) -> None:
        connection.execute("PRAGMA foreign_keys = ON").close()

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.engine.begin() as connection:
            initialize_schema(connection)

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[Session]:
        with self.sessions.begin() as session:
            # Lock before reading so concurrent status changes cannot use stale state.
            session.connection().exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
            yield session

    def check_readable(self) -> None:
        with self.engine.connect() as connection:
            for table in Base.metadata.sorted_tables:
                connection.execute(select(table).limit(0)).close()

    def dispose(self) -> None:
        self.engine.dispose()
