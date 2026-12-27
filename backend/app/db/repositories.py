from __future__ import annotations

from typing import Any

from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.asynchronous.collection import AsyncCollection
from pymongo.asynchronous.database import AsyncDatabase

from backend.app.models.message import Message
from backend.app.models.thread import AgentSettings, PendingApproval, Thread, ThreadStatus, utc_now


class _Unset:
    """Sentinel distinguishing omitted optional fields from explicit None."""


UNSET = _Unset()


def _to_mongo_doc(model_data: dict[str, Any]) -> dict[str, Any]:
    """Convert a model dictionary with `id` into a Mongo document with `_id`."""
    doc = dict(model_data)
    doc["_id"] = doc.pop("id")
    return doc


def _from_mongo_doc(doc: dict[str, Any]) -> dict[str, Any]:
    """Convert a Mongo document with `_id` back to a model dictionary with `id`."""
    data = dict(doc)
    data["id"] = str(data.pop("_id"))
    return data


async def ensure_indexes(db: AsyncDatabase[dict[str, Any]]) -> None:
    """Create MongoDB indexes needed for thread and message queries."""
    await db["threads"].create_index([("updated_at", DESCENDING)])
    await db["messages"].create_index([("thread_id", ASCENDING), ("created_at", ASCENDING)])


class ThreadRepository:
    """MongoDB persistence operations for Thread documents."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._collection: AsyncCollection[dict[str, Any]] = db["threads"]

    async def create(self, thread: Thread) -> Thread:
        """Insert a new thread and return the stored model."""
        doc = _to_mongo_doc(thread.model_dump())
        await self._collection.insert_one(doc)
        return thread

    async def get(self, thread_id: str) -> Thread | None:
        """Fetch a thread by ID, or return None if not found."""
        doc = await self._collection.find_one({"_id": thread_id})
        if doc is None:
            return None
        return Thread.model_validate(_from_mongo_doc(doc))

    async def delete(self, thread_id: str) -> bool:
        """Delete a thread document and report whether it existed."""
        result = await self._collection.delete_one({"_id": thread_id})
        return result.deleted_count > 0

    async def list(self, limit: int = 100) -> list[Thread]:
        """List threads ordered by most recently updated first."""
        cursor = self._collection.find().sort([("updated_at", DESCENDING), ("_id", ASCENDING)]).limit(limit)
        docs = await cursor.to_list(length=limit)
        return [Thread.model_validate(_from_mongo_doc(doc)) for doc in docs]

    async def recover_interrupted_runs(self) -> list[str]:
        """Mark persisted runs as stopped after a process restart."""
        running_docs = await self._collection.find({"status": ThreadStatus.RUNNING.value}).to_list(
            length=None
        )
        approval_docs = await self._collection.find({"awaiting_approval": True}).to_list(
            length=None
        )
        thread_ids = {str(doc["_id"]) for doc in running_docs}
        thread_ids.update(str(doc["_id"]) for doc in approval_docs)
        recovered: list[str] = []
        for thread_id in thread_ids:
            thread = await self.update(
                thread_id,
                status=ThreadStatus.STOPPED,
                active_run_id=None,
                awaiting_approval=False,
                pending_approval=None,
                last_error="Backend restarted while this run was active.",
            )
            if thread is not None:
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
        updates: dict[str, Any] = {"updated_at": utc_now()}
        if title is not None:
            updates["title"] = title
        if agent is not None:
            updates["agent"] = agent
        if workspace is not None:
            updates["workspace"] = workspace
        if not isinstance(source_workspace, _Unset):
            updates["source_workspace"] = source_workspace
        if status is not None:
            updates["status"] = status.value
        if settings is not None:
            updates["settings"] = settings.model_dump()
        if not isinstance(active_run_id, _Unset):
            updates["active_run_id"] = active_run_id
        if not isinstance(agent_session_id, _Unset):
            updates["agent_session_id"] = agent_session_id
        if awaiting_approval is not None:
            updates["awaiting_approval"] = awaiting_approval
        if not isinstance(pending_approval, _Unset):
            updates["pending_approval"] = (
                pending_approval.model_dump() if pending_approval is not None else None
            )
        if not isinstance(last_error, _Unset):
            updates["last_error"] = last_error

        doc = await self._collection.find_one_and_update(
            {"_id": thread_id},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
        if doc is None:
            return None
        return Thread.model_validate(_from_mongo_doc(doc))


class MessageRepository:
    """MongoDB persistence operations for Message documents."""

    def __init__(self, db: AsyncDatabase[dict[str, Any]]) -> None:
        self._collection: AsyncCollection[dict[str, Any]] = db["messages"]

    async def append(self, message: Message) -> Message:
        """Append a message to a thread's history."""
        doc = _to_mongo_doc(message.model_dump())
        await self._collection.insert_one(doc)
        return message

    async def list_by_thread(self, thread_id: str, limit: int = 500) -> list[Message]:
        """List messages for a thread ordered chronologically."""
        cursor = (
            self._collection.find({"thread_id": thread_id})
            .sort([("created_at", ASCENDING), ("_id", ASCENDING)])
            .limit(limit)
        )
        docs = await cursor.to_list(length=limit)
        return [Message.model_validate(_from_mongo_doc(doc)) for doc in docs]

    async def delete_by_thread(self, thread_id: str) -> int:
        """Delete all persisted messages belonging to one thread."""
        result = await self._collection.delete_many({"thread_id": thread_id})
        return result.deleted_count
