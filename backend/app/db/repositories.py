from __future__ import annotations

import sqlite3
from typing import Any

from backend.app.db.sqlite import SQLiteDatabase
from backend.app.models.message import Message
from backend.app.models.run import RunOutcome, RunRecord, RunSummary
from backend.app.models.thread import (
    AgentSettings,
    PendingApproval,
    Thread,
    ThreadStatus,
    utc_now,
)


class _Unset:
    """Sentinel distinguishing omitted optional fields from explicit None."""


UNSET = _Unset()


class ThreadRepository:
    """SQLite persistence operations for threads."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    async def create(self, thread: Thread) -> Thread:
        """Insert a new thread and return the stored model."""
        await self.database.call(
            lambda conn: conn.execute(
                "INSERT INTO threads(id,updated_at,status,awaiting_approval,payload_json) "
                "VALUES(?,?,?,?,?)",
                (
                    thread.id,
                    thread.updated_at.isoformat(),
                    thread.status.value,
                    int(thread.awaiting_approval),
                    thread.model_dump_json(),
                ),
            ),
            write=True,
        )
        return thread

    async def get(self, thread_id: str) -> Thread | None:
        """Fetch a thread by ID, or return None if not found."""
        row = await self.database.call(
            lambda conn: conn.execute(
                "SELECT payload_json FROM threads WHERE id=?", (thread_id,)
            ).fetchone()
        )
        return Thread.model_validate_json(row[0]) if row else None

    async def delete(self, thread_id: str) -> bool:
        """Delete a thread (cascading messages/events) and report whether it existed."""
        return await self.database.call(
            lambda conn: conn.execute(
                "DELETE FROM threads WHERE id=?", (thread_id,)
            ).rowcount
            > 0,
            write=True,
        )

    async def list(self, limit: int = 100) -> list[Thread]:
        """List threads ordered by most recently updated first."""
        rows = await self.database.call(
            lambda conn: conn.execute(
                "SELECT payload_json FROM threads "
                "ORDER BY updated_at DESC,id ASC LIMIT ?",
                (limit,),
            ).fetchall()
        )
        return [Thread.model_validate_json(row[0]) for row in rows]

    async def recover_interrupted_runs(self) -> list[str]:
        """Mark persisted runs as stopped after a process restart."""
        rows = await self.database.call(
            lambda conn: conn.execute(
                "SELECT id FROM threads WHERE status=? OR awaiting_approval=1",
                (ThreadStatus.RUNNING.value,),
            ).fetchall()
        )
        recovered: list[str] = []
        for row in rows:
            thread_id = row[0]
            result = await self.update(
                thread_id,
                status=ThreadStatus.STOPPED,
                active_run_id=None,
                awaiting_approval=False,
                pending_approval=None,
                last_error="Backend restarted while this run was active.",
            )
            if result is not None:
                recovered.append(thread_id)
        return recovered

    async def update(
        self,
        thread_id: str,
        *,
        title: str | None = None,
        agent: str | None = None,
        workspace: str | None = None,
        source_workspace: str | None | _Unset = UNSET,
        status: ThreadStatus | None = None,
        settings: AgentSettings | None = None,
        active_run_id: str | None | _Unset = UNSET,
        agent_session_id: str | None | _Unset = UNSET,
        awaiting_approval: bool | None = None,
        pending_approval: PendingApproval | None | _Unset = UNSET,
        last_error: str | None | _Unset = UNSET,
    ) -> Thread | None:
        """Update selected fields on a thread and return the updated model."""

        def update_row(conn: sqlite3.Connection) -> Thread | None:
            row = conn.execute(
                "SELECT payload_json FROM threads WHERE id=?", (thread_id,)
            ).fetchone()
            if row is None:
                return None
            thread = Thread.model_validate_json(row[0])
            changes: dict[str, Any] = {"updated_at": utc_now()}
            for name, value in (
                ("title", title),
                ("agent", agent),
                ("workspace", workspace),
                ("status", status),
                ("settings", settings),
                ("awaiting_approval", awaiting_approval),
            ):
                if value is not None:
                    changes[name] = value
            for name, value in (
                ("source_workspace", source_workspace),
                ("active_run_id", active_run_id),
                ("agent_session_id", agent_session_id),
                ("pending_approval", pending_approval),
                ("last_error", last_error),
            ):
                if not isinstance(value, _Unset):
                    changes[name] = value
            updated = thread.model_copy(update=changes)
            conn.execute(
                "UPDATE threads SET updated_at=?,status=?,awaiting_approval=?,payload_json=? "
                "WHERE id=?",
                (
                    updated.updated_at.isoformat(),
                    updated.status.value,
                    int(updated.awaiting_approval),
                    updated.model_dump_json(),
                    thread_id,
                ),
            )
            return updated

        return await self.database.call(update_row, write=True)

    async def clear_pending_approval(
        self, thread_id: str, request_id: str
    ) -> Thread | None:
        """Clear an answered approval unless a newer request replaced it."""

        def clear_row(conn: sqlite3.Connection) -> Thread | None:
            row = conn.execute(
                "SELECT payload_json FROM threads WHERE id=?", (thread_id,)
            ).fetchone()
            if row is None:
                return None
            thread = Thread.model_validate_json(row[0])
            pending = thread.pending_approval
            if pending is not None and pending.request_id != request_id:
                # The agent already moved on to a newer permission request.
                return thread
            updated = thread.model_copy(
                update={
                    "updated_at": utc_now(),
                    "awaiting_approval": False,
                    "pending_approval": None,
                }
            )
            conn.execute(
                "UPDATE threads SET updated_at=?,status=?,awaiting_approval=?,payload_json=? "
                "WHERE id=?",
                (
                    updated.updated_at.isoformat(),
                    updated.status.value,
                    int(updated.awaiting_approval),
                    updated.model_dump_json(),
                    thread_id,
                ),
            )
            return updated

        return await self.database.call(clear_row, write=True)


class RunRepository:
    """SQLite persistence operations for per-run traces and outcomes."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    async def save(self, record: RunRecord) -> RunRecord:
        """Insert or update a run record and return it."""
        await self.database.call(
            lambda conn: conn.execute(
                "INSERT INTO runs(run_id,thread_id,started_at,outcome,payload_json) "
                "VALUES(?,?,?,?,?) "
                "ON CONFLICT(run_id) DO UPDATE SET "
                "thread_id=excluded.thread_id, started_at=excluded.started_at, "
                "outcome=excluded.outcome, payload_json=excluded.payload_json",
                (
                    record.run_id,
                    record.thread_id,
                    record.started_at.isoformat(),
                    record.outcome.value,
                    record.model_dump_json(),
                ),
            ),
            write=True,
        )
        return record

    async def get(self, run_id: str) -> RunRecord | None:
        """Fetch a run record by ID, or return None if not found."""
        row = await self.database.call(
            lambda conn: conn.execute(
                "SELECT payload_json FROM runs WHERE run_id=?", (run_id,)
            ).fetchone()
        )
        return RunRecord.model_validate_json(row[0]) if row else None

    async def list(self, limit: int = 100) -> list[RunRecord]:
        """List runs ordered by most recent start time first."""
        rows = await self.database.call(
            lambda conn: conn.execute(
                "SELECT payload_json FROM runs "
                "ORDER BY started_at DESC, run_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        )
        return [RunRecord.model_validate_json(row[0]) for row in rows]

    async def list_summaries(self, limit: int = 100) -> list[RunSummary]:
        """List compact run summaries ordered by most recent start time first."""
        return [RunSummary.from_record(record) for record in await self.list(limit=limit)]

    async def delete_by_thread(self, thread_id: str) -> int:
        """Delete all run records belonging to one thread."""
        return await self.database.call(
            lambda conn: conn.execute(
                "DELETE FROM runs WHERE thread_id=?", (thread_id,)
            ).rowcount,
            write=True,
        )

    async def recover_interrupted_runs(self) -> list[str]:
        """Mark runs left active after a backend restart as errors."""
        rows = await self.database.call(
            lambda conn: conn.execute(
                "SELECT payload_json FROM runs WHERE outcome=?",
                (RunOutcome.RUNNING.value,),
            ).fetchall()
        )
        recovered: list[str] = []
        for row in rows:
            record = RunRecord.model_validate_json(row[0])
            completed_at = utc_now()
            duration_ms = max(
                0, int((completed_at - record.started_at).total_seconds() * 1000)
            )
            updated = record.model_copy(
                update={
                    "outcome": RunOutcome.ERROR,
                    "completed_at": completed_at,
                    "duration_ms": max(record.duration_ms, duration_ms),
                    "error": "Backend restarted while this run was active.",
                }
            )
            await self.save(updated)
            recovered.append(record.run_id)
        return recovered


class MessageRepository:
    """SQLite persistence operations for messages."""

    def __init__(self, database: SQLiteDatabase) -> None:
        self.database = database

    async def append(self, message: Message) -> Message:
        """Append a message to a thread's history."""
        await self.database.call(
            lambda conn: conn.execute(
                "INSERT INTO messages(id,thread_id,created_at,payload_json) "
                "VALUES(?,?,?,?)",
                (
                    message.id,
                    message.thread_id,
                    message.created_at.isoformat(),
                    message.model_dump_json(),
                ),
            ),
            write=True,
        )
        return message

    async def list_by_thread(self, thread_id: str, limit: int = 500) -> list[Message]:
        """List messages for a thread ordered chronologically."""
        rows = await self.database.call(
            lambda conn: conn.execute(
                "SELECT payload_json FROM messages WHERE thread_id=? "
                "ORDER BY created_at,id LIMIT ?",
                (thread_id, limit),
            ).fetchall()
        )
        return [Message.model_validate_json(row[0]) for row in rows]

    async def delete_by_thread(self, thread_id: str) -> int:
        """Delete all persisted messages belonging to one thread."""
        return await self.database.call(
            lambda conn: conn.execute(
                "DELETE FROM messages WHERE thread_id=?", (thread_id,)
            ).rowcount,
            write=True,
        )
