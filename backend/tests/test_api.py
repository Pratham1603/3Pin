import asyncio
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import httpx
from pymongo import DESCENDING, ReturnDocument

from backend.app.agents import (
    AcpAgentConfig,
    AgentCapabilities,
    AgentRegistry,
    FakeAdapter,
)
from backend.app.config import Settings
from backend.app.db.redis_client import thread_stream_key
from backend.app.db.repositories import ThreadRepository
from backend.app.main import create_app
from backend.app.models import Message, MessageRole, PendingApproval, Thread, ThreadStatus


class _DeleteResult:
    def __init__(self, deleted_count: int) -> None:
        self.deleted_count = deleted_count


class _InMemoryCursor:
    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs
        self._sort_spec: list[tuple[str, int]] = []
        self._limit_value: int | None = None

    def sort(self, key_or_list: list[tuple[str, int]]) -> "_InMemoryCursor":
        self._sort_spec = list(key_or_list)
        return self

    def limit(self, length: int) -> "_InMemoryCursor":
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


class _InMemoryCollection:
    def __init__(self) -> None:
        self.docs: dict[Any, dict[str, Any]] = {}

    async def insert_one(self, doc: dict[str, Any]) -> None:
        stored = deepcopy(doc)
        self.docs[stored["_id"]] = stored

    async def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        for doc in self.docs.values():
            if all(doc.get(k) == v for k, v in query.items()):
                return deepcopy(doc)
        return None

    async def delete_one(self, query: dict[str, Any]) -> _DeleteResult:
        for doc_id, doc in list(self.docs.items()):
            if all(doc.get(key) == value for key, value in query.items()):
                del self.docs[doc_id]
                return _DeleteResult(1)
        return _DeleteResult(0)

    async def delete_many(self, query: dict[str, Any]) -> _DeleteResult:
        matched = [
            doc_id
            for doc_id, doc in self.docs.items()
            if all(doc.get(key) == value for key, value in query.items())
        ]
        for doc_id in matched:
            del self.docs[doc_id]
        return _DeleteResult(len(matched))

    def find(self, query: dict[str, Any] | None = None) -> _InMemoryCursor:
        query = query or {}
        matched = [
            deepcopy(doc)
            for doc in self.docs.values()
            if all(doc.get(k) == v for k, v in query.items())
        ]
        return _InMemoryCursor(matched)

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


class _InMemoryDatabase:
    def __init__(self) -> None:
        self.collections: dict[str, _InMemoryCollection] = {}

    def __getitem__(self, name: str) -> _InMemoryCollection:
        if name not in self.collections:
            self.collections[name] = _InMemoryCollection()
        return self.collections[name]


class _InMemoryRedisStreams:
    def __init__(self) -> None:
        self._streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self._seq = 0

    async def xadd(
        self,
        name: str,
        fields: dict[str, str],
        maxlen: int | None = None,
        approximate: bool = True,
    ) -> str:
        self._seq += 1
        stream_id = f"1000-{self._seq}"
        items = self._streams.setdefault(name, [])
        items.append((stream_id, dict(fields)))
        if maxlen is not None and len(items) > maxlen:
            self._streams[name] = items[-maxlen:]
        return stream_id

    async def delete(self, name: str) -> int:
        return int(self._streams.pop(name, None) is not None)

    @staticmethod
    def _parse_id(stream_id: str) -> tuple[int, int]:
        ms, seq = stream_id.split("-")
        return int(ms), int(seq)

    async def xrange(
        self,
        name: str,
        min: str = "-",
        max: str = "+",
        count: int | None = None,
    ) -> list[tuple[str, dict[str, str]]]:
        items = self._streams.get(name, [])
        exclusive = min.startswith("(")
        min_key = min[1:] if exclusive else min
        result: list[tuple[str, dict[str, str]]] = []
        for entry_id, fields in items:
            if min_key != "-":
                entry_tuple = self._parse_id(entry_id)
                min_tuple = self._parse_id(min_key)
                if exclusive and entry_tuple <= min_tuple:
                    continue
                if not exclusive and entry_tuple < min_tuple:
                    continue
            result.append((entry_id, dict(fields)))
            if count is not None and len(result) >= count:
                break
        return result


class _SlowFakeAdapter(FakeAdapter):
    name = "slow-fake"
    display_name = "Slow Fake"

    def __init__(self) -> None:
        super().__init__(step_delay=0.25)


def _build_test_app(tmp_path: Path):
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    registry.register(_SlowFakeAdapter)
    settings = Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path)])
    db = _InMemoryDatabase()
    redis = _InMemoryRedisStreams()
    return create_app(
        settings,
        registry=registry,
        mongo_db=db,
        redis_client=redis,
    )


async def test_new_conversation_clears_agent_session_id(tmp_path: Path) -> None:
    """The new-conversation endpoint clears saved agent context for idle threads."""
    app = _build_test_app(tmp_path)
    thread_repo = ThreadRepository(app.state.mongo_db)  # type: ignore[arg-type]
    thread = await thread_repo.create(
        Thread(
            id="t-new-conversation",
            workspace=str(tmp_path),
            agent_session_id="old-agent-session",
        )
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        response = await client.post(f"/threads/{thread.id}/new-conversation")

    assert response.status_code == 200
    assert response.json()["agent_session_id"] is None


async def test_startup_recovers_threads_left_active_after_restart(tmp_path: Path) -> None:
    """A new backend process clears stale run and approval state on startup."""
    db = _InMemoryDatabase()
    thread_repo = ThreadRepository(db)  # type: ignore[arg-type]
    running = await thread_repo.create(
        Thread(
            id="stale-running",
            status=ThreadStatus.RUNNING,
            active_run_id="old-run",
            awaiting_approval=True,
            pending_approval=PendingApproval(
                request_id="old-request", title="Old approval"
            ),
        )
    )
    awaiting_only = await thread_repo.create(
        Thread(
            id="stale-approval",
            status=ThreadStatus.IDLE,
            active_run_id="old-run-2",
            awaiting_approval=True,
            pending_approval=PendingApproval(
                request_id="old-request-2", title="Old approval"
            ),
        )
    )
    await thread_repo.create(Thread(id="idle-thread"))

    app = create_app(
        Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path)]),
        mongo_db=db,
        redis_client=_InMemoryRedisStreams(),
    )
    async with app.router.lifespan_context(app):
        recovered_running = await thread_repo.get(running.id)
        recovered_approval = await thread_repo.get(awaiting_only.id)
        assert recovered_running is not None
        assert recovered_running.status == ThreadStatus.STOPPED
        assert recovered_running.active_run_id is None
        assert recovered_running.awaiting_approval is False
        assert recovered_running.pending_approval is None
        assert recovered_running.last_error == "Backend restarted while this run was active."
        assert recovered_approval is not None
        assert recovered_approval.status == ThreadStatus.STOPPED
        assert recovered_approval.active_run_id is None
        assert recovered_approval.awaiting_approval is False
        assert recovered_approval.pending_approval is None


async def test_list_agents_and_thread_crud_validation(tmp_path: Path) -> None:
    """Verify /agents, /threads CRUD, and 404/422 error responses without Docker."""
    sub_dir = tmp_path / "repo"
    sub_dir.mkdir()
    outside_dir = tmp_path.parent

    app = _build_test_app(tmp_path)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        agents_resp = await client.get("/agents")
        assert agents_resp.status_code == 200
        assert [a["name"] for a in agents_resp.json()] == ["fake", "slow-fake"]

        # 422 on unknown agent or outside workspace
        bad_agent = await client.post(
            "/threads",
            json={"title": "Bad", "agent": "does-not-exist", "workspace": str(tmp_path)},
        )
        assert bad_agent.status_code == 422

        bad_ws = await client.post(
            "/threads",
            json={"title": "Bad WS", "agent": "fake", "workspace": str(outside_dir)},
        )
        assert bad_ws.status_code == 422

        # 201 create thread
        created = await client.post(
            "/threads",
            json={"title": "Fix bug", "agent": "fake", "workspace": str(tmp_path)},
        )
        assert created.status_code == 201
        thread_id = created.json()["id"]

        model_options = await client.get(f"/threads/{thread_id}/model-options")
        assert model_options.status_code == 200
        assert model_options.json() == [
            {"value": "fake/default", "name": "Fake Default"},
            {"value": "fake/fast", "name": "Fake Fast"},
        ]

        # GET /threads + GET /threads/{id}
        listed = await client.get("/threads")
        assert listed.status_code == 200
        assert [t["id"] for t in listed.json()] == [thread_id]
        await client.post(
            "/threads",
            json={"title": "Second thread", "agent": "fake", "workspace": str(tmp_path)},
        )
        limited = await client.get("/threads", params={"limit": 1})
        assert limited.status_code == 200
        assert len(limited.json()) == 1
        assert (await client.get("/threads", params={"limit": 0})).status_code == 422

        detail = await client.get(f"/threads/{thread_id}")
        assert detail.status_code == 200
        assert detail.json()["messages"] == []

        assert (await client.get("/threads/missing")).status_code == 404

        # PATCH /threads/{id}
        patched = await client.patch(
            f"/threads/{thread_id}",
            json={"title": "Updated", "agent": "slow-fake", "workspace": str(sub_dir)},
        )
        assert patched.status_code == 200
        assert patched.json()["title"] == "Updated"
        assert patched.json()["agent"] == "slow-fake"
        assert patched.json()["workspace"] == str(sub_dir)

        model_patched = await client.patch(
            f"/threads/{thread_id}",
            json={
                "settings": {
                    "model": "fake/fast",
                    "timeout_seconds": 600,
                    "extra_args": [],
                }
            },
        )
        assert model_patched.status_code == 200
        assert model_patched.json()["settings"]["model"] == "fake/fast"

        assert (
            await client.patch(f"/threads/{thread_id}", json={"agent": "bad-agent"})
        ).status_code == 422
        assert (
            await client.patch("/threads/missing", json={"title": "Nope"})
        ).status_code == 404


async def test_delete_thread_removes_messages_and_event_stream(tmp_path: Path) -> None:
    """Delete removes an idle thread and its associated data, but refuses active runs."""
    app = _build_test_app(tmp_path)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        created = await client.post(
            "/threads",
            json={"title": "Delete me", "agent": "fake", "workspace": str(tmp_path)},
        )
        thread_id = created.json()["id"]
        await app.state.message_repo.append(
            Message(
                thread_id=thread_id,
                role=MessageRole.USER,
                content="hello",
            )
        )
        stream_key = thread_stream_key(thread_id)
        await app.state.redis_client.xadd(stream_key, {"payload": "event"})

        deleted = await client.delete(f"/threads/{thread_id}")
        assert deleted.status_code == 204
        assert (await client.get(f"/threads/{thread_id}")).status_code == 404
        assert await app.state.message_repo.list_by_thread(thread_id) == []
        assert stream_key not in app.state.redis_client._streams

        active = await client.post(
            "/threads",
            json={"title": "Active thread", "agent": "fake", "workspace": str(tmp_path)},
        )
        active_id = active.json()["id"]
        await app.state.thread_repo.update(active_id, status=ThreadStatus.RUNNING)
        refused = await client.delete(f"/threads/{active_id}")
        assert refused.status_code == 409
        assert await app.state.thread_repo.get(active_id) is not None


async def test_thread_worktree_diff_and_dirty_delete_protection(tmp_path: Path) -> None:
    """Managed thread diffs use the base commit and dirty worktrees block deletion."""
    repo = tmp_path / "source"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test User"],
        check=True,
        capture_output=True,
    )
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "README.md"], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "initial"],
        check=True,
        capture_output=True,
    )

    app = _build_test_app(tmp_path)
    app.state.settings = Settings(
        _env_file=None,
        allowed_workspace_roots=[str(tmp_path)],
        worktree_root=str(tmp_path / "managed-worktrees"),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        created = await client.post(
            "/threads",
            json={"title": "Isolated", "agent": "fake", "workspace": str(repo)},
        )
        assert created.status_code == 201
        payload = created.json()
        assert payload["workspace_mode"] == "worktree"
        assert payload["source_workspace"] == str(repo.resolve())
        assert payload["workspace"] != payload["source_workspace"]
        worktree = Path(payload["worktree_path"])
        another_project = tmp_path / "another-project"
        another_project.mkdir()

        pinned = await client.patch(
            f"/threads/{payload['id']}",
            json={"workspace": str(another_project)},
        )
        assert pinned.status_code == 409
        pinned = await client.patch(
            f"/threads/{payload['id']}", json={"workspace": str(repo)}
        )
        assert pinned.status_code == 200
        assert pinned.json()["workspace"] == payload["workspace"]

        (worktree / "README.md").write_text("thread edit\n", encoding="utf-8")

        diff_response = await client.get(f"/threads/{payload['id']}/diff")
        assert diff_response.status_code == 200
        assert "+thread edit" in diff_response.json()["diff"]

        refused = await client.delete(f"/threads/{payload['id']}")
        assert refused.status_code == 409
        assert worktree.exists()
        assert (await client.get(f"/threads/{payload['id']}")).status_code == 200

        (worktree / "README.md").write_text("base\n", encoding="utf-8")
        deleted = await client.delete(f"/threads/{payload['id']}")
        assert deleted.status_code == 204
        assert not worktree.exists()


async def test_message_run_cursor_polling_conflict_and_stop(tmp_path: Path) -> None:
    """Verify 202 run start, cursor polling, 409 conflicts while running, and stop."""
    app = _build_test_app(tmp_path)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        assert (
            await client.post("/threads/missing/messages", json={"content": "hi"})
        ).status_code == 404
        assert (await client.get("/threads/missing/events")).status_code == 404
        assert (await client.post("/threads/missing/stop")).status_code == 404

        # 1. Complete run with FakeAdapter and poll cursor incrementally
        t1_resp = await client.post(
            "/threads",
            json={"title": "Fast run", "agent": "fake", "workspace": str(tmp_path)},
        )
        t1_id = t1_resp.json()["id"]

        msg_resp = await client.post(
            f"/threads/{t1_id}/messages",
            json={"content": "Summarize repo"},
        )
        assert msg_resp.status_code == 202
        body = msg_resp.json()
        assert body["thread_id"] == t1_id
        assert body["run_id"]
        assert body["message"]["role"] == "user"

        seen_events = []
        cursor: str | None = None
        for _ in range(30):
            params = {"after": cursor} if cursor else {}
            ev_resp = await client.get(f"/threads/{t1_id}/events", params=params)
            assert ev_resp.status_code == 200
            ev_data = ev_resp.json()
            seen_events.extend(ev_data["events"])
            cursor = ev_data["last_id"]
            if any(e["type"] == "done" for e in seen_events):
                break
            await asyncio.sleep(0.05)

        assert any(e["type"] == "done" for e in seen_events)
        # Polling again with last cursor returns no duplicates
        again = await client.get(f"/threads/{t1_id}/events", params={"after": cursor})
        assert again.status_code == 200
        assert again.json()["events"] == []

        detail = (await client.get(f"/threads/{t1_id}")).json()
        assert detail["status"] == "idle"
        assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]

        # 2. While slow run is active: PATCH and second POST /messages return 409, then stop -> stopped
        t2_resp = await client.post(
            "/threads",
            json={"title": "Slow run", "agent": "slow-fake", "workspace": str(tmp_path)},
        )
        t2_id = t2_resp.json()["id"]

        start2 = await client.post(f"/threads/{t2_id}/messages", json={"content": "Wait"})
        assert start2.status_code == 202

        conflict_patch = await client.patch(
            f"/threads/{t2_id}", json={"agent": "fake"}
        )
        assert conflict_patch.status_code == 409

        conflict_msg = await client.post(
            f"/threads/{t2_id}/messages", json={"content": "Double start"}
        )
        assert conflict_msg.status_code == 409

        stop_resp = await client.post(f"/threads/{t2_id}/stop")
        assert stop_resp.status_code == 200
        assert stop_resp.json()["status"] == "stopped"


async def test_get_thread_diff_endpoint_and_errors(tmp_path: Path) -> None:
    """Verify GET /threads/{id}/diff returns diff, untracked files, and 404/422 errors."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True, capture_output=True)
    tracked = repo / "hello.py"
    tracked.write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "hello.py"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)

    tracked.write_text("x = 2\n", encoding="utf-8")
    (repo / "new.txt").write_text("new\n", encoding="utf-8")

    app = _build_test_app(tmp_path)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        assert (await client.get("/threads/missing/diff")).status_code == 404

        created = await client.post(
            "/threads",
            json={"title": "Diff check", "agent": "fake", "workspace": str(repo)},
        )
        tid = created.json()["id"]

        diff_resp = await client.get(f"/threads/{tid}/diff")
        assert diff_resp.status_code == 200
        payload = diff_resp.json()
        assert payload["is_git_repo"] is True
        assert "+x = 2" in payload["diff"]
        assert payload["untracked_files"] == ["new.txt"]
        assert payload["untracked_previews"] == {"new.txt": "new\n"}
        assert payload["untracked_skipped"] == {}
        assert payload["truncated"] is False

        # Shrink allowed_workspace_roots on app.state.settings to verify 422 guard
        app.state.settings = Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path / "other")])
        forbidden = await client.get(f"/threads/{tid}/diff")
        assert forbidden.status_code == 422


async def test_approvals_endpoint_approve_decline_404_and_409(tmp_path: Path) -> None:
    """Verify POST /threads/{id}/approvals handles approve, 404, and 409 double-answer."""
    fake_acp_script = str(Path(__file__).resolve().parent / "fixtures" / "fake_acp_agent.py")
    registry = AgentRegistry()
    registry.register_acp(
        AcpAgentConfig(
            id="acp-approve",
            display_name="ACP Approve",
            command=sys.executable,
            args=[fake_acp_script],
            capabilities=AgentCapabilities(supports_streaming=True, supports_stop=True, supports_approvals=True),
            approval_timeout_seconds=10.0,
        )
    )
    settings = Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path)])
    app = create_app(
        settings,
        registry=registry,
        mongo_db=_InMemoryDatabase(),
        redis_client=_InMemoryRedisStreams(),
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        assert (
            await client.post(
                "/threads/missing/approvals",
                json={"request_id": "r1", "decision": "approve"},
            )
        ).status_code == 404

        created = await client.post(
            "/threads",
            json={"title": "Approval flow", "agent": "acp-approve", "workspace": str(tmp_path)},
        )
        tid = created.json()["id"]

        run = await client.post(f"/threads/{tid}/messages", json={"content": "[ask]"})
        assert run.status_code == 202

        pending_req = None
        for _ in range(100):
            detail = (await client.get(f"/threads/{tid}")).json()
            if detail["awaiting_approval"] and detail["pending_approval"] is not None:
                pending_req = detail["pending_approval"]
                break
            await asyncio.sleep(0.05)
        assert pending_req is not None
        req_id = pending_req["request_id"]

        assert (
            await client.post(
                f"/threads/{tid}/approvals",
                json={"request_id": "unknown-req", "decision": "approve"},
            )
        ).status_code == 404

        ok = await client.post(
            f"/threads/{tid}/approvals",
            json={"request_id": req_id, "decision": "approve"},
        )
        assert ok.status_code == 200
        assert ok.json()["awaiting_approval"] is False

        dup = await client.post(
            f"/threads/{tid}/approvals",
            json={"request_id": req_id, "decision": "decline"},
        )
        assert dup.status_code == 409

        for _ in range(40):
            detail = (await client.get(f"/threads/{tid}")).json()
            if detail["status"] == "idle":
                break
            await asyncio.sleep(0.05)
        assert detail["status"] == "idle"
        assert "Permission outcome: selected option=once" in detail["messages"][1]["content"]


async def test_new_thread_auto_titled_from_first_prompt(tmp_path: Path) -> None:
    """Verify threads with default title 'New thread' take a ~40-char title from the first prompt."""
    app = _build_test_app(tmp_path)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        t_default = (
            await client.post(
                "/threads",
                json={"agent": "fake", "workspace": str(tmp_path)},
            )
        ).json()
        assert t_default["title"] == "New thread"

        long_prompt = "Edit   README.md\nand add this exact line at the bottom: Hello from 3PIN"
        resp = await client.post(
            f"/threads/{t_default['id']}/messages",
            json={"content": long_prompt},
        )
        assert resp.status_code == 202

        detail = (await client.get(f"/threads/{t_default['id']}")).json()
        assert len(detail["title"]) <= 40
        assert detail["title"].startswith("Edit README.md and add this")
        assert detail["title"].endswith("...")

        # Explicit custom title should be preserved
        t_custom = (
            await client.post(
                "/threads",
                json={"title": "Keep my title", "agent": "fake", "workspace": str(tmp_path)},
            )
        ).json()
        await client.post(
            f"/threads/{t_custom['id']}/messages",
            json={"content": "Some prompt"},
        )
        custom_detail = (await client.get(f"/threads/{t_custom['id']}")).json()
        assert custom_detail["title"] == "Keep my title"
