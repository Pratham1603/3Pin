from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo import DESCENDING, ReturnDocument

from backend.app.db.repositories import MessageRepository, ThreadRepository, ensure_indexes
from backend.app.models import AgentSettings, Message, MessageRole, Thread, ThreadStatus


class FakeAsyncCursor:
    """Minimal in-memory cursor mimicking PyMongo's async find cursor."""

    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs
        self._sort_spec: list[tuple[str, int]] = []
        self._limit_value: int | None = None

    def sort(self, key_or_list: list[tuple[str, int]]) -> "FakeAsyncCursor":
        self._sort_spec = list(key_or_list)
        return self

    def limit(self, length: int) -> "FakeAsyncCursor":
        self._limit_value = length
        return self

    async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        result = list(self._docs)
        for field, direction in reversed(self._sort_spec):
            result.sort(key=lambda d: d[field], reverse=(direction == DESCENDING))
        cap = self._limit_value if self._limit_value is not None else length
        if cap is not None:
            result = result[:cap]
        return [deepcopy(doc) for doc in result]


class FakeAsyncCollection:
    """Minimal in-memory collection mimicking PyMongo's AsyncCollection."""

    def __init__(self) -> None:
        self.docs: dict[Any, dict[str, Any]] = {}
        self.indexes: list[list[tuple[str, int]]] = []

    async def create_index(self, keys: list[tuple[str, int]]) -> str:
        self.indexes.append(list(keys))
        return "_".join(f"{name}_{direction}" for name, direction in keys)

    async def insert_one(self, doc: dict[str, Any]) -> None:
        stored = deepcopy(doc)
        self.docs[stored["_id"]] = stored

    async def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        for doc in self.docs.values():
            if all(doc.get(k) == v for k, v in query.items()):
                return deepcopy(doc)
        return None

    async def delete_one(self, query: dict[str, Any]) -> Any:
        for doc_id, doc in list(self.docs.items()):
            if all(doc.get(key) == value for key, value in query.items()):
                del self.docs[doc_id]
                return type("DeleteResult", (), {"deleted_count": 1})()
        return type("DeleteResult", (), {"deleted_count": 0})()

    async def delete_many(self, query: dict[str, Any]) -> Any:
        matched = [
            doc_id
            for doc_id, doc in self.docs.items()
            if all(doc.get(key) == value for key, value in query.items())
        ]
        for doc_id in matched:
            del self.docs[doc_id]
        return type("DeleteResult", (), {"deleted_count": len(matched)})()

    def find(self, query: dict[str, Any] | None = None) -> FakeAsyncCursor:
        query = query or {}
        matched = [
            deepcopy(doc)
            for doc in self.docs.values()
            if all(doc.get(k) == v for k, v in query.items())
        ]
        return FakeAsyncCursor(matched)

    async def find_one_and_update(
        self,
        query: dict[str, Any],
        update: dict[str, Any],
        return_document: ReturnDocument = ReturnDocument.BEFORE,
    ) -> dict[str, Any] | None:
        for doc_id, doc in self.docs.items():
            if all(doc.get(k) == v for k, v in query.items()):
                before = deepcopy(doc)
                if "$set" in update:
                    doc.update(deepcopy(update["$set"]))
                self.docs[doc_id] = doc
                return deepcopy(doc) if return_document == ReturnDocument.AFTER else before
        return None


class FakeAsyncDatabase:
    """Minimal in-memory database returning FakeAsyncCollection per name."""

    def __init__(self) -> None:
        self.collections: dict[str, FakeAsyncCollection] = {}

    def __getitem__(self, name: str) -> FakeAsyncCollection:
        if name not in self.collections:
            self.collections[name] = FakeAsyncCollection()
        return self.collections[name]


async def test_ensure_indexes() -> None:
    """Verify repository indexes are registered on threads and messages collections."""
    db = FakeAsyncDatabase()
    await ensure_indexes(db)  # type: ignore[arg-type]

    assert [("updated_at", DESCENDING)] in db["threads"].indexes
    assert len(db["messages"].indexes) == 1


async def test_thread_repository_create_get_list() -> None:
    """Verify creating, fetching, and ordering threads by updated_at desc."""
    db = FakeAsyncDatabase()
    repo = ThreadRepository(db)  # type: ignore[arg-type]

    t1_time = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    t2_time = t1_time + timedelta(minutes=5)

    t1 = Thread(id="t1", title="First", created_at=t1_time, updated_at=t1_time)
    t2 = Thread(id="t2", title="Second", agent="claude_code", created_at=t2_time, updated_at=t2_time)

    await repo.create(t1)
    await repo.create(t2)

    fetched = await repo.get("t1")
    assert fetched is not None
    assert fetched.title == "First"
    assert await repo.get("missing") is None

    listed = await repo.list()
    assert [t.id for t in listed] == ["t2", "t1"]


async def test_thread_repository_update_and_clear_nullable_fields() -> None:
    """Verify updating thread fields and explicitly clearing nullable fields."""
    db = FakeAsyncDatabase()
    repo = ThreadRepository(db)  # type: ignore[arg-type]

    old_time = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    thread = Thread(
        id="t1",
        title="Initial",
        agent="fake",
        workspace="./app",
        status=ThreadStatus.RUNNING,
        active_run_id="run-1",
        last_error="previous error",
        created_at=old_time,
        updated_at=old_time,
    )
    await repo.create(thread)

    updated = await repo.update(
        "t1",
        title="Renamed",
        agent="claude_code",
        workspace="./other",
        status=ThreadStatus.IDLE,
        settings=AgentSettings(model="sonnet", timeout_seconds=300),
        active_run_id=None,
        last_error=None,
    )
    assert updated is not None
    assert updated.title == "Renamed"
    assert updated.agent == "claude_code"
    assert updated.workspace == "./other"
    assert updated.status == ThreadStatus.IDLE
    assert updated.settings.model == "sonnet"
    assert updated.settings.timeout_seconds == 300
    assert updated.active_run_id is None
    assert updated.last_error is None
    assert updated.updated_at > old_time

    assert await repo.update("nonexistent", title="Nope") is None


async def test_message_repository_append_and_list_chronological() -> None:
    """Verify messages are appended, isolated by thread, and ordered chronologically."""
    db = FakeAsyncDatabase()
    repo = MessageRepository(db)  # type: ignore[arg-type]

    base = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
    m2 = Message(
        id="m2",
        thread_id="t1",
        role=MessageRole.ASSISTANT,
        content="Done",
        agent="fake",
        run_id="r1",
        created_at=base + timedelta(seconds=10),
    )
    m1 = Message(
        id="m1",
        thread_id="t1",
        role=MessageRole.USER,
        content="Run tests",
        created_at=base,
    )
    other = Message(
        id="m3",
        thread_id="t2",
        role=MessageRole.USER,
        content="Other thread",
        created_at=base,
    )

    await repo.append(m2)
    await repo.append(m1)
    await repo.append(other)

    t1_messages = await repo.list_by_thread("t1")
    assert [m.id for m in t1_messages] == ["m1", "m2"]
    assert t1_messages[0].role == MessageRole.USER
    assert t1_messages[1].agent == "fake"

    limited = await repo.list_by_thread("t1", limit=1)
    assert [m.id for m in limited] == ["m1"]


async def test_repositories_delete_thread_and_its_messages() -> None:
    """Delete helpers remove only the requested thread and its messages."""
    db = FakeAsyncDatabase()
    threads = ThreadRepository(db)  # type: ignore[arg-type]
    messages = MessageRepository(db)  # type: ignore[arg-type]
    await threads.create(Thread(id="t1"))
    await threads.create(Thread(id="t2"))
    await messages.append(
        Message(thread_id="t1", role=MessageRole.USER, content="one")
    )
    await messages.append(
        Message(thread_id="t2", role=MessageRole.USER, content="two")
    )

    assert await messages.delete_by_thread("t1") == 1
    assert await threads.delete("t1") is True
    assert await threads.delete("t1") is False
    assert await threads.get("t1") is None
    assert await threads.get("t2") is not None
    assert [message.content for message in await messages.list_by_thread("t2")] == ["two"]
