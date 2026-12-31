from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from pathlib import Path
from typing import Callable, TypeVar

from backend.app.models.events import AgentEvent

T = TypeVar("T")
EVENT_RETENTION = 5000
SCHEMA_VERSION = 2


class SQLiteDatabase:
    """Small async facade over SQLite, running each connection in a worker thread."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    async def initialize(self) -> None:
        """Create the data directory, enable WAL, and apply the local schema."""
        self.path.parent.mkdir(parents=True, exist_ok=True)

        def setup() -> None:
            with self._connect() as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS threads (
                        id TEXT PRIMARY KEY,
                        updated_at TEXT NOT NULL,
                        status TEXT NOT NULL,
                        awaiting_approval INTEGER NOT NULL,
                        payload_json TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_threads_updated
                        ON threads(updated_at DESC, id ASC);
                    CREATE TABLE IF NOT EXISTS messages (
                        id TEXT PRIMARY KEY,
                        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                        created_at TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_messages_thread_created
                        ON messages(thread_id, created_at, id);
                    CREATE TABLE IF NOT EXISTS events (
                        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                        seq INTEGER NOT NULL,
                        payload_json TEXT NOT NULL,
                        PRIMARY KEY(thread_id, seq)
                    );
                    CREATE TABLE IF NOT EXISTS runs (
                        run_id TEXT PRIMARY KEY,
                        thread_id TEXT NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
                        started_at TEXT NOT NULL,
                        outcome TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_runs_started
                        ON runs(started_at DESC, run_id DESC);
                    CREATE INDEX IF NOT EXISTS idx_runs_thread_started
                        ON runs(thread_id, started_at DESC, run_id DESC);
                    """
                )
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

        await asyncio.to_thread(setup)

    async def call(
        self,
        operation: Callable[[sqlite3.Connection], T],
        *,
        write: bool = False,
    ) -> T:
        """Run a short database operation in a worker thread."""

        def run() -> T:
            with self._connect() as conn:
                if write:
                    conn.execute("BEGIN IMMEDIATE")
                try:
                    result = operation(conn)
                    if write:
                        conn.commit()
                    return result
                except BaseException:
                    if write:
                        conn.rollback()
                    raise

        return await asyncio.to_thread(run)

    async def ping(self) -> bool:
        """Return True if the SQLite file can answer a simple query."""
        try:
            return await self.call(
                lambda conn: conn.execute("SELECT 1").fetchone()[0] == 1
            )
        except (sqlite3.Error, OSError):
            return False

    async def close(self) -> None:
        """Checkpoint the WAL when the store is closed."""
        if not self.path.exists():
            return

        def checkpoint() -> None:
            with self._connect() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

        with contextlib.suppress(sqlite3.Error, OSError):
            await asyncio.to_thread(checkpoint)


class SQLiteEventStore:
    """Persist bounded, ordered event streams in SQLite."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    async def append(self, event: AgentEvent) -> str:
        """Append one event and return its opaque cursor ID."""
        payload = event.model_dump_json(exclude={"id"})

        def insert(conn: sqlite3.Connection) -> str:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE thread_id=?",
                (event.thread_id,),
            ).fetchone()
            seq = int(row[0])
            conn.execute(
                "INSERT INTO events(thread_id,seq,payload_json) VALUES(?,?,?)",
                (event.thread_id, seq, payload),
            )
            conn.execute(
                "DELETE FROM events WHERE thread_id=? AND seq<=?",
                (event.thread_id, seq - EVENT_RETENTION),
            )
            return f"e1:{seq}"

        return await self.database.call(insert, write=True)

    async def read(
        self,
        thread_id: str,
        after: str | None = None,
        count: int = 100,
    ) -> list[AgentEvent]:
        """Read events strictly after the opaque `after` cursor."""
        seq = 0
        if after:
            try:
                version, raw_seq = after.split(":", 1)
                if version != "e1":
                    return []
                seq = int(raw_seq)
            except (ValueError, TypeError):
                return []
        rows = await self.database.call(
            lambda conn: conn.execute(
                "SELECT seq,payload_json FROM events "
                "WHERE thread_id=? AND seq>? ORDER BY seq LIMIT ?",
                (thread_id, seq, max(0, count)),
            ).fetchall()
        )
        return [
            AgentEvent.model_validate_json(row["payload_json"]).model_copy(
                update={"id": f"e1:{row['seq']}"}
            )
            for row in rows
        ]

    async def delete_thread(self, thread_id: str) -> None:
        """Delete all retained events for a thread."""
        await self.database.call(
            lambda conn: conn.execute(
                "DELETE FROM events WHERE thread_id=?", (thread_id,)
            ),
            write=True,
        )
