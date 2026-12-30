from datetime import datetime, timezone
from pathlib import Path

from backend.app.db.repositories import MessageRepository, ThreadRepository
from backend.app.db.sqlite import SQLiteDatabase, SQLiteEventStore
from backend.app.models import Message, MessageRole, Thread, ThreadStatus
from scripts.migrate_mongo_to_sqlite import (
    document_to_message,
    document_to_thread,
    migrate_threads_and_messages,
)


class _FakeSource:
    def __init__(
        self,
        thread_docs: list[dict],
        message_docs: list[dict],
    ) -> None:
        self._thread_docs = thread_docs
        self._message_docs = message_docs

    def read_threads(self) -> list[Thread]:
        return [document_to_thread(doc) for doc in self._thread_docs]

    def read_messages(self) -> list[Message]:
        return [document_to_message(doc) for doc in self._message_docs]


def _mongo_doc(model: Thread | Message) -> dict:
    data = model.model_dump()
    data["_id"] = data.pop("id")
    return data


async def test_document_converters_handle_legacy_mongo_ids() -> None:
    created = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    thread = Thread(
        id="legacy-thread",
        title="Legacy",
        status=ThreadStatus.IDLE,
        created_at=created,
        updated_at=created,
    )
    message = Message(
        id="legacy-message",
        thread_id="legacy-thread",
        role=MessageRole.USER,
        content="old prompt",
        created_at=created,
    )

    converted_thread = document_to_thread(_mongo_doc(thread))
    converted_message = document_to_message(_mongo_doc(message))

    assert converted_thread == thread
    assert converted_message == message


async def test_migration_copies_threads_and_messages_idempotently(
    tmp_path: Path,
) -> None:
    created = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    thread = Thread(
        id="legacy-1",
        title="Old thread",
        agent="fake",
        workspace="<WORKSPACE>",
        created_at=created,
        updated_at=created,
    )
    message = Message(
        id="legacy-msg-1",
        thread_id="legacy-1",
        role=MessageRole.USER,
        content="old prompt",
        created_at=created,
    )
    orphan = Message(
        id="legacy-msg-orphan",
        thread_id="missing-thread",
        role=MessageRole.USER,
        content="orphan",
        created_at=created,
    )
    source = _FakeSource(
        [_mongo_doc(thread)],
        [_mongo_doc(message), _mongo_doc(orphan)],
    )
    database = SQLiteDatabase(tmp_path / "migration.sqlite3")

    first = await migrate_threads_and_messages(source, database)
    assert first.threads_imported == 1
    assert first.threads_skipped == 0
    assert first.messages_imported == 1
    assert first.messages_skipped == 0
    assert first.messages_orphaned == 1

    threads = ThreadRepository(database)
    messages = MessageRepository(database)
    events = SQLiteEventStore(database)
    assert (await threads.get("legacy-1")) == thread
    assert [m.id for m in await messages.list_by_thread("legacy-1")] == [
        "legacy-msg-1"
    ]
    assert await events.read("legacy-1") == []

    second = await migrate_threads_and_messages(source, database)
    assert second.threads_imported == 0
    assert second.threads_skipped == 1
    assert second.messages_imported == 0
    assert second.messages_skipped == 1
    assert second.messages_orphaned == 1
    await database.close()


async def test_migration_dry_run_does_not_create_database(tmp_path: Path) -> None:
    thread = Thread(id="legacy-1")
    message = Message(
        thread_id="legacy-1", role=MessageRole.USER, content="old prompt"
    )
    source = _FakeSource([_mongo_doc(thread)], [_mongo_doc(message)])
    path = tmp_path / "dry-run.sqlite3"
    database = SQLiteDatabase(path)

    report = await migrate_threads_and_messages(source, database, dry_run=True)

    assert report.threads_imported == 1
    assert report.messages_imported == 1
    assert not path.exists()
