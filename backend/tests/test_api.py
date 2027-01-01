import asyncio
import subprocess
import sys
from pathlib import Path

import httpx

from backend.app.agents import (
    AcpAgentConfig,
    AgentCapabilities,
    AgentRegistry,
    FakeAdapter,
)
from backend.app.config import Settings
from backend.app.db.repositories import RunRepository, ThreadRepository
from backend.app.db.sqlite import SQLiteDatabase
from backend.app.main import create_app
from backend.app.models import (
    AgentEvent,
    AgentEventType,
    Message,
    MessageRole,
    PendingApproval,
    RunOutcome,
    RunRecord,
    RunToolCall,
    RunTraceEvent,
    Thread,
    ThreadStatus,
    TokenUsage,
)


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
    return create_app(
        settings,
        registry=registry,
        database=SQLiteDatabase(tmp_path / "api-test.sqlite3"),
    )


async def test_new_conversation_clears_agent_session_id(tmp_path: Path) -> None:
    """The new-conversation endpoint clears saved agent context for idle threads."""
    app = _build_test_app(tmp_path)
    await app.state.database.initialize()
    thread_repo = ThreadRepository(app.state.database)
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
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client,
    ):
        response = await client.post(f"/threads/{thread.id}/new-conversation")

    assert response.status_code == 200
    assert response.json()["agent_session_id"] is None


async def test_startup_recovers_threads_left_active_after_restart(tmp_path: Path) -> None:
    """A new backend process clears stale run and approval state on startup."""
    db = SQLiteDatabase(tmp_path / "recovery-test.sqlite3")
    await db.initialize()
    thread_repo = ThreadRepository(db)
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
    run_repo = RunRepository(db)
    await run_repo.save(
        RunRecord(
            run_id="stale-run",
            thread_id=running.id,
            agent="fake",
            workspace=".",
            outcome=RunOutcome.RUNNING,
        )
    )

    app = create_app(
        Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path)]),
        database=db,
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
        recovered_run = await run_repo.get("stale-run")
        assert recovered_run is not None
        assert recovered_run.outcome == RunOutcome.ERROR
        assert recovered_run.completed_at is not None
        assert "restarted" in (recovered_run.error or "").lower()


async def test_runs_endpoints_list_detail_export_and_auth_errors(tmp_path: Path) -> None:
    """Runs API lists summaries, returns full traces, exports JSON, and 404s missing."""
    app = _build_test_app(tmp_path)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client,
    ):
        created = await client.post(
            "/threads",
            json={"title": "Runs API", "agent": "fake", "workspace": str(tmp_path)},
        )
        assert created.status_code == 201
        thread_id = created.json()["id"]

        run = RunRecord(
            run_id="run-api-1",
            thread_id=thread_id,
            agent="fake",
            workspace=str(tmp_path),
            prompt="Trace me",
            duration_ms=120,
            outcome=RunOutcome.COMPLETED,
            stop_reason="end_turn",
            token_usage=TokenUsage(
                input_tokens=4,
                output_tokens=2,
                total_tokens=6,
                thought_tokens=1,
            ),
            events=[
                RunTraceEvent(seq=1, type=AgentEventType.STATUS, text="working"),
                RunTraceEvent(
                    seq=2,
                    type=AgentEventType.TOOL_START,
                    tool_name="read_file",
                    metadata={"tool_call_id": "tc-1", "kind": "read"},
                ),
                RunTraceEvent(
                    seq=3,
                    type=AgentEventType.TOOL_END,
                    tool_name="read_file",
                    tool_output="ok",
                    metadata={"tool_call_id": "tc-1", "status": "completed"},
                ),
                RunTraceEvent(seq=4, type=AgentEventType.DONE),
            ],
            tool_calls=[
                RunToolCall(
                    tool_call_id="tc-1",
                    tool_name="read_file",
                    tool_kind="read",
                    status="completed",
                    output="ok",
                    started_at=RunTraceEvent(seq=1, type=AgentEventType.STATUS).timestamp,
                    duration_ms=10,
                )
            ],
        )
        await app.state.run_repo.save(run)

        listed = await client.get("/runs")
        assert listed.status_code == 200
        summaries = listed.json()
        assert len(summaries) == 1
        summary = summaries[0]
        assert summary["run_id"] == "run-api-1"
        assert summary["thread_id"] == thread_id
        assert summary["agent"] == "fake"
        assert summary["outcome"] == "completed"
        assert summary["duration_ms"] == 120
        assert summary["event_count"] == 4
        assert summary["tool_call_count"] == 1
        assert summary["token_usage"]["total_tokens"] == 6

        assert (await client.get("/runs", params={"limit": 1})).json()[0]["run_id"] == "run-api-1"
        assert (await client.get("/runs", params={"limit": 0})).status_code == 422

        detail = await client.get("/runs/run-api-1")
        assert detail.status_code == 200
        detail_json = detail.json()
        assert detail_json["run_id"] == "run-api-1"
        assert detail_json["prompt"] == "Trace me"
        assert [event["type"] for event in detail_json["events"]] == [
            "status",
            "tool_start",
            "tool_end",
            "done",
        ]
        assert detail_json["tool_calls"][0]["tool_name"] == "read_file"
        assert detail_json["token_usage"]["input_tokens"] == 4

        exported = await client.get("/runs/run-api-1/export")
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("application/json")
        assert (
            exported.headers["content-disposition"]
            == 'attachment; filename="run-run-api-1.json"'
        )
        assert exported.json() == detail_json

        missing = await client.get("/runs/missing-run")
        assert missing.status_code == 404
        missing_export = await client.get("/runs/missing-run/export")
        assert missing_export.status_code == 404


async def test_list_agents_and_thread_crud_validation(tmp_path: Path) -> None:
    """Verify /agents, /threads CRUD, and 404/422 error responses without external services."""
    sub_dir = tmp_path / "repo"
    sub_dir.mkdir()
    outside_dir = tmp_path.parent

    app = _build_test_app(tmp_path)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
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
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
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
        await app.state.event_store.append(
            AgentEvent(
                thread_id=thread_id,
                run_id="delete-run",
                type=AgentEventType.STATUS,
                text="event",
            )
        )
        assert len(await app.state.event_store.read(thread_id)) == 1

        deleted = await client.delete(f"/threads/{thread_id}")
        assert deleted.status_code == 204
        assert (await client.get(f"/threads/{thread_id}")).status_code == 404
        assert await app.state.message_repo.list_by_thread(thread_id) == []
        assert await app.state.event_store.read(thread_id) == []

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
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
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
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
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
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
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
        database=SQLiteDatabase(tmp_path / "approvals-test.sqlite3"),
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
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
        approval_deadline = asyncio.get_running_loop().time() + 15.0
        while asyncio.get_running_loop().time() < approval_deadline:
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

        run_deadline = asyncio.get_running_loop().time() + 15.0
        while asyncio.get_running_loop().time() < run_deadline:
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
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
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
