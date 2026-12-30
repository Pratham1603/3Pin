"""One-time read-only migration of threads and messages from legacy MongoDB."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Protocol

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.config import Settings
from backend.app.db.sqlite import SQLiteDatabase
from backend.app.models.message import Message
from backend.app.models.thread import Thread


@dataclass
class MigrationReport:
    """Counts from one migration pass."""

    threads_imported: int = 0
    threads_skipped: int = 0
    messages_imported: int = 0
    messages_skipped: int = 0
    messages_orphaned: int = 0


class MigrationSource(Protocol):
    """Read-only source of legacy threads and messages."""

    def read_threads(self) -> list[Thread]: ...

    def read_messages(self) -> list[Message]: ...


def document_to_thread(doc: Mapping[str, Any]) -> Thread:
    """Convert an old Mongo thread document (`_id`) into a Thread model."""
    data = dict(doc)
    if "_id" in data:
        data["id"] = str(data.pop("_id"))
    return Thread.model_validate(data)


def document_to_message(doc: Mapping[str, Any]) -> Message:
    """Convert an old Mongo message document (`_id`) into a Message model."""
    data = dict(doc)
    if "_id" in data:
        data["id"] = str(data.pop("_id"))
    return Message.model_validate(data)


class MongoReadOnlySource:
    """Read legacy documents from MongoDB without writing to it."""

    def __init__(
        self,
        uri: str,
        database_name: str,
        *,
        timeout_ms: int = 3000,
    ) -> None:
        try:
            from pymongo import MongoClient
        except ImportError as exc:
            raise RuntimeError(
                "PyMongo is required only for the optional migration. "
                "Install the migration extra with: uv sync --extra migration"
            ) from exc
        self._client = MongoClient(
            uri,
            tz_aware=True,
            serverSelectionTimeoutMS=timeout_ms,
            connectTimeoutMS=timeout_ms,
        )
        self._database_name = database_name

    def read_threads(self) -> list[Thread]:
        database = self._client[self._database_name]
        return [document_to_thread(doc) for doc in database["threads"].find({})]

    def read_messages(self) -> list[Message]:
        database = self._client[self._database_name]
        return [document_to_message(doc) for doc in database["messages"].find({})]

    def close(self) -> None:
        self._client.close()


async def migrate_threads_and_messages(
    source: MigrationSource,
    database: SQLiteDatabase,
    *,
    dry_run: bool = False,
) -> MigrationReport:
    """Copy threads and messages idempotently; Redis events are not migrated."""
    threads = source.read_threads()
    messages = source.read_messages()
    report = MigrationReport()
    if dry_run:
        report.threads_imported = len(threads)
        report.messages_imported = len(messages)
        return report

    await database.initialize()

    def import_rows(conn: Any) -> None:
        existing_threads = {
            row[0] for row in conn.execute("SELECT id FROM threads").fetchall()
        }
        existing_messages = {
            row[0] for row in conn.execute("SELECT id FROM messages").fetchall()
        }
        known_threads = set(existing_threads)
        for thread in threads:
            if thread.id in known_threads:
                report.threads_skipped += 1
                continue
            conn.execute(
                "INSERT INTO threads(id,updated_at,status,awaiting_approval,payload_json) "
                "VALUES(?,?,?,?,?)",
                (
                    thread.id,
                    thread.updated_at.isoformat(),
                    thread.status.value,
                    int(thread.awaiting_approval),
                    thread.model_dump_json(),
                ),
            )
            known_threads.add(thread.id)
            report.threads_imported += 1

        for message in messages:
            if message.thread_id not in known_threads:
                report.messages_orphaned += 1
                continue
            if message.id in existing_messages:
                report.messages_skipped += 1
                continue
            conn.execute(
                "INSERT INTO messages(id,thread_id,created_at,payload_json) "
                "VALUES(?,?,?,?)",
                (
                    message.id,
                    message.thread_id,
                    message.created_at.isoformat(),
                    message.model_dump_json(),
                ),
            )
            existing_messages.add(message.id)
            report.messages_imported += 1

    await database.call(import_rows, write=True)
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Copy threads and messages from legacy MongoDB into local SQLite. "
            "MongoDB is only read; Redis event history is not migrated."
        )
    )
    parser.add_argument(
        "--mongo-uri",
        default=os.environ.get("MONGO_URI", "mongodb://127.0.0.1:27017"),
        help="Legacy MongoDB URI (default: MONGO_URI or mongodb://127.0.0.1:27017).",
    )
    parser.add_argument(
        "--mongo-db",
        default=os.environ.get("MONGO_DB", "3pin"),
        help="Legacy MongoDB database name (default: MONGO_DB or 3pin).",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="3PIN data directory (default: app data directory / THREE_PIN_DATA_DIR).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Read and count legacy records without writing to SQLite.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.data_dir:
        settings = Settings(_env_file=None, data_dir=args.data_dir)
    else:
        settings = Settings()
    database = SQLiteDatabase(settings.sqlite_path)
    try:
        source: MigrationSource = MongoReadOnlySource(args.mongo_uri, args.mongo_db)
    except RuntimeError as exc:
        print(str(exc))
        return 1
    try:
        report = asyncio.run(
            migrate_threads_and_messages(source, database, dry_run=args.dry_run)
        )
    finally:
        source.close()
    prefix = "Would import" if args.dry_run else "Imported"
    print(
        f"{prefix} {report.threads_imported} threads "
        f"({report.threads_skipped} skipped), "
        f"{report.messages_imported} messages "
        f"({report.messages_skipped} skipped, "
        f"{report.messages_orphaned} orphaned). "
        f"SQLite target: {settings.sqlite_path}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
