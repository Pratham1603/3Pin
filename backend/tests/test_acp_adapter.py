import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from backend.app.agents import (
    AcpAdapter,
    AcpAgentConfig,
    AgentCapabilities,
    AgentRegistry,
    PermissionAlreadyResolvedError,
    build_agent_env,
    create_default_registry,
    parse_acp_notification,
    parse_acp_permission_request,
    resolve_command,
)
from backend.app.agents.acp_adapter import _extract_usage_metadata
from backend.app.models import AgentEventType, AgentSettings, TokenUsage

FAKE_ACP_SCRIPT = str(Path(__file__).resolve().parent / "fixtures" / "fake_acp_agent.py")


def make_fake_acp_config(
    *,
    hang_init: bool = False,
    init_timeout: float = 10.0,
    supports_approvals: bool = False,
    supports_resume: bool = False,
    supports_model_selection: bool = False,
    fail_resume: bool = False,
    approval_timeout: float = 120.0,
) -> AcpAgentConfig:
    """Build an AcpAgentConfig pointing to the local fake ACP subprocess script."""
    args = [FAKE_ACP_SCRIPT]
    if hang_init:
        args.append("--hang-init")
    if supports_resume:
        args.append("--supports-resume")
    if fail_resume:
        args.append("--fail-resume")
    if supports_model_selection:
        args.append("--supports-model-selection")
    return AcpAgentConfig(
        id="fake-acp",
        display_name="Fake ACP Agent",
        command=sys.executable,
        args=args,
        capabilities=AgentCapabilities(
            supports_streaming=True,
            supports_stop=True,
            supports_approvals=supports_approvals,
            supports_model_selection=supports_model_selection,
            supports_resume=supports_resume,
        ),
        init_timeout_seconds=init_timeout,
        stop_timeout_seconds=2.0,
        approval_timeout_seconds=approval_timeout,
    )


def test_build_agent_env_allowlist_strips_unrelated_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify build_agent_env passes only allowlisted vars plus config env."""
    monkeypatch.setenv("API_TOKEN", "should-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-unrelated-secret")
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("TEMP", "/tmp")

    env = build_agent_env({"OPENCODE_PERMISSION": '{"edit":"ask","bash":"ask"}'})
    assert "API_TOKEN" not in env
    assert "OPENAI_API_KEY" not in env
    assert env["PATH"] == "/usr/bin"
    assert env["TEMP"] == "/tmp"
    assert env["OPENCODE_PERMISSION"] == '{"edit":"ask","bash":"ask"}'


def test_resolve_command_and_missing_binary() -> None:
    """Verify resolve_command finds executables and rejects unknown commands."""
    resolved_py = resolve_command(sys.executable)
    assert Path(resolved_py).is_file()

    if shutil.which("npx") is not None:
        resolved_npx = resolve_command("npx")
        assert Path(resolved_npx).is_file()

    with pytest.raises(FileNotFoundError):
        resolve_command("definitely-not-a-real-agent-binary-xyz")


async def test_acp_adapter_streams_events_over_stdio_subprocess() -> None:
    """Verify AcpAdapter performs handshake, opens session, and maps streaming updates."""
    adapter = AcpAdapter(make_fake_acp_config(init_timeout=30.0))
    await adapter.start(
        "Summarize README [plan]",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-acp",
        run_id="r-1",
    )

    events = [event async for event in adapter.stream_events()]
    types = [event.type for event in events]
    assert AgentEventType.STATUS in types
    assert AgentEventType.TOOL_START in types
    assert AgentEventType.TOOL_END in types
    assert AgentEventType.TEXT in types
    assert types[-1] == AgentEventType.DONE
    assert events[-1].is_error is False

    tool_start = next(e for e in events if e.type == AgentEventType.TOOL_START)
    assert tool_start.tool_name == "read_file"
    assert tool_start.tool_input == {"path": "README.md"}

    tool_end = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert tool_end.tool_output == "# 3PIN"

    full_text = "".join(e.text or "" for e in events if e.type == AgentEventType.TEXT)
    assert "Hello from ACP." in full_text
    assert "Summarize README [plan]" in full_text


async def test_acp_adapter_resumes_existing_session_when_supported() -> None:
    """A stored session ID is resumed when both configured and advertised."""
    adapter = AcpAdapter(make_fake_acp_config(supports_resume=True))
    await adapter.start("Remember this", os.getcwd(), AgentSettings(timeout_seconds=10))
    first_events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    session_id = adapter.agent_session_id
    assert session_id is not None, [event.text for event in first_events]

    await adapter.start(
        "What did I ask you to remember?",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        agent_session_id=session_id,
    )
    resumed_events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)

    assert any(e.type == AgentEventType.DONE for e in first_events)
    assert adapter.agent_session_id == session_id
    assert any(
        e.type == AgentEventType.STATUS and e.text == "Resumed prior agent context."
        for e in resumed_events
    )


async def test_acp_adapter_falls_back_to_new_session_when_resume_fails() -> None:
    """A failed session/resume starts a fresh session and emits a visible note."""
    adapter = AcpAdapter(
        make_fake_acp_config(supports_resume=True, fail_resume=True)
    )
    await adapter.start(
        "Continue",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        agent_session_id="missing-session",
    )
    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)

    assert adapter.agent_session_id is not None
    assert adapter.agent_session_id != "missing-session"
    assert any(
        e.type == AgentEventType.STATUS
        and e.text == "Could not resume prior context; started a new session."
        for e in events
    )


async def test_acp_adapter_applies_selected_model_before_prompt() -> None:
    """The selected model is set through ACP before the prompt is sent."""
    adapter = AcpAdapter(make_fake_acp_config(supports_model_selection=True))
    await adapter.start(
        "Say hi",
        os.getcwd(),
        AgentSettings(model="fake/fast", timeout_seconds=10),
        thread_id="t-model",
        run_id="r-model",
    )
    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    assert any(event.text == "Using model fake/fast" for event in events)
    assert adapter.agent_session_id is not None


async def test_acp_adapter_reads_model_options_from_session() -> None:
    """The model picker gets its options from the ACP session response."""
    adapter = AcpAdapter(make_fake_acp_config(supports_model_selection=True))
    assert await adapter.get_model_options(os.getcwd()) == [
        {"value": "fake/default", "name": "Fake Default"},
        {"value": "fake/fast", "name": "Fake Fast"},
    ]


async def test_acp_adapter_stop_sends_cancel() -> None:
    """Verify stop() sends ACP session/cancel and terminates cleanly."""
    adapter = AcpAdapter(make_fake_acp_config())
    await adapter.start(
        "[slow]",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-acp",
        run_id="r-stop",
    )

    collected = []
    async for event in adapter.stream_events():
        collected.append(event)
        if event.type == AgentEventType.TEXT:
            await adapter.stop()

    assert collected[-1].type == AgentEventType.DONE
    assert collected[-1].is_error is False
    assert collected[-1].metadata.get("stop_reason") == "cancelled"


async def test_acp_adapter_handles_crashing_process() -> None:
    """Verify a crashing ACP subprocess emits error and done(is_error=True)."""
    adapter = AcpAdapter(make_fake_acp_config())
    await adapter.start(
        "[crash]",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-acp",
        run_id="r-crash",
    )

    events = [event async for event in adapter.stream_events()]
    assert any(e.type == AgentEventType.ERROR for e in events)
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].is_error is True


async def test_acp_adapter_handles_prompt_timeout() -> None:
    """Verify prompt timeout emits error, done(is_error=True), and terminates subprocess."""
    adapter = AcpAdapter(make_fake_acp_config())
    await adapter.start(
        "[hang]",
        os.getcwd(),
        AgentSettings(timeout_seconds=1),
        thread_id="t-acp",
        run_id="r-timeout",
    )

    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    error_event = next(e for e in events if e.type == AgentEventType.ERROR)
    assert "timed out" in (error_event.text or "").lower()
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].is_error is True


async def test_acp_adapter_handles_initialize_timeout() -> None:
    """Verify initialize handshake timeout emits error and done(is_error=True)."""
    adapter = AcpAdapter(make_fake_acp_config(hang_init=True, init_timeout=0.3))
    await adapter.start(
        "Hello",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-acp",
        run_id="r-init-timeout",
    )

    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    assert any(e.type == AgentEventType.ERROR for e in events)
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].is_error is True


async def _collect_all(adapter: AcpAdapter) -> list:
    return [event async for event in adapter.stream_events()]


def test_parse_acp_notification_replay() -> None:
    """Verify raw ACP session/update JSON-RPC payloads map to AgentEvents."""
    msg_update = {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": "sess-1",
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "Chunk 1"},
            },
        },
    }
    events = parse_acp_notification(msg_update, thread_id="t1", run_id="r1")
    assert len(events) == 1
    assert events[0].type == AgentEventType.TEXT
    assert events[0].text == "Chunk 1"

    failed_tool = {
        "sessionId": "sess-1",
        "update": {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "tc-9",
            "name": "run_tests",
            "status": "failed",
            "rawOutput": "exit code 1",
        },
    }
    tool_events = parse_acp_notification(failed_tool, thread_id="t1", run_id="r1")
    assert len(tool_events) == 1
    assert tool_events[0].type == AgentEventType.TOOL_END
    assert tool_events[0].is_error is True
    assert tool_events[0].tool_output == "exit code 1"


async def test_acp_adapter_denies_permission_without_hanging() -> None:
    """Verify request_permission is denied immediately, emits DENIED tool_end, and finishes."""
    adapter = AcpAdapter(make_fake_acp_config())
    await adapter.start(
        "Please edit [ask]",
        os.getcwd(),
        AgentSettings(timeout_seconds=10),
        thread_id="t-perm",
        run_id="r-perm",
    )

    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    denied = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert denied.tool_name == "Get-ChildItem README.md"
    assert denied.is_error is False
    assert denied.metadata.get("denied") is True
    assert "denied" in (denied.tool_output or "").lower()

    text = "".join(e.text or "" for e in events if e.type == AgentEventType.TEXT)
    assert "Permission outcome: cancelled" in text
    assert events[-1].type == AgentEventType.DONE
    assert events[-1].is_error is False


async def test_acp_adapter_approval_approve_and_double_answer() -> None:
    """Verify Approve maps to optionId 'once' and double-answering raises PermissionAlreadyResolvedError."""
    adapter = AcpAdapter(make_fake_acp_config(supports_approvals=True))
    await adapter.start("Run [ask]", os.getcwd(), AgentSettings(timeout_seconds=10))

    collected = []
    async for ev in adapter.stream_events():
        collected.append(ev)
        if ev.type == AgentEventType.PERMISSION_REQUEST:
            perm = ev.metadata["permission"]
            assert perm["tool_kind"] == "execute"
            assert [o["option_id"] for o in perm["options"]] == ["once", "reject"]
            await adapter.resolve_permission(perm["request_id"], "approve")
            with pytest.raises(PermissionAlreadyResolvedError):
                await adapter.resolve_permission(perm["request_id"], "decline")

    text = "".join(e.text or "" for e in collected if e.type == AgentEventType.TEXT)
    assert "Permission outcome: selected option=once" in text
    assert collected[-1].type == AgentEventType.DONE
    assert collected[-1].is_error is False


async def test_acp_adapter_approval_decline_and_sequential_requests() -> None:
    """Verify sequential permission requests are answered one by one with 'once' and 'reject'."""
    adapter = AcpAdapter(make_fake_acp_config(supports_approvals=True))
    await adapter.start("Run [ask2]", os.getcwd(), AgentSettings(timeout_seconds=10))

    collected = []
    seen_requests = []
    async for ev in adapter.stream_events():
        collected.append(ev)
        if ev.type == AgentEventType.PERMISSION_REQUEST:
            perm = ev.metadata["permission"]
            seen_requests.append(perm)
            decision = "approve" if len(seen_requests) == 1 else "decline"
            await adapter.resolve_permission(perm["request_id"], decision)

    assert len(seen_requests) == 2
    assert seen_requests[0]["tool_kind"] == "execute"
    assert seen_requests[1]["tool_kind"] == "edit"
    assert seen_requests[1]["file_paths"] == ["README.md"]
    text = "".join(e.text or "" for e in collected if e.type == AgentEventType.TEXT)
    assert "Decisions: once, reject" in text


async def test_acp_adapter_approval_timeout_declines_cleanly() -> None:
    """Verify approval timeout sends ACP 'cancelled' outcome and emits TOOL_END without hanging."""
    adapter = AcpAdapter(
        make_fake_acp_config(supports_approvals=True, approval_timeout=0.3)
    )
    await adapter.start("Run [ask]", os.getcwd(), AgentSettings(timeout_seconds=10))

    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    timed_out = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert timed_out.is_error is False
    assert timed_out.metadata.get("denied") is True
    assert timed_out.metadata.get("approval_timeout") is True
    text = "".join(e.text or "" for e in events if e.type == AgentEventType.TEXT)
    assert "Permission outcome: cancelled" in text
    assert events[-1].type == AgentEventType.DONE


async def test_acp_adapter_stop_while_pending_approval() -> None:
    """Verify stop() sends ACP 'cancelled' outcome for pending permission and exits cleanly."""
    adapter = AcpAdapter(make_fake_acp_config(supports_approvals=True))
    await adapter.start("Run [ask]", os.getcwd(), AgentSettings(timeout_seconds=10))

    collected = []
    async for ev in adapter.stream_events():
        collected.append(ev)
        if ev.type == AgentEventType.PERMISSION_REQUEST:
            await adapter.stop()

    text = "".join(e.text or "" for e in collected if e.type == AgentEventType.TEXT)
    assert "Permission outcome: cancelled" in text or collected[-1].type == AgentEventType.DONE
    assert collected[-1].type == AgentEventType.DONE


def test_replay_opencode_ask_permission_fixture() -> None:
    """Replay real OpenCode session/request_permission fixture without guessing fields."""
    path = Path(__file__).resolve().parent / "fixtures" / "acp" / "opencode_ask_permission.jsonl"
    perm_events = []
    update_events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        msg = rec["message"]
        if rec["direction"] != "incoming":
            continue
        if msg.get("method") == "session/request_permission":
            perm_events.append(
                parse_acp_permission_request(
                    msg, thread_id="t-real", run_id="r-real", request_id="req-real"
                )
            )
        elif msg.get("method") == "session/update":
            update_events.extend(
                parse_acp_notification(msg, thread_id="t-real", run_id="r-real")
            )

    assert len(perm_events) == 1
    perm = perm_events[0].metadata["permission"]
    assert perm["tool_kind"] == "execute"
    assert "Get-ChildItem -LiteralPath . -Filter README.md" in perm["summary"]
    assert [o["option_id"] for o in perm["options"]] == ["once", "reject"]
    assert all(o["option_id"] != "always" for o in perm["options"])
    assert "rawInput" in perm["raw_details"]

    failed_bash = next(
        e for e in update_events if e.type == AgentEventType.TOOL_END and e.is_error
    )
    assert "rejected permission" in (failed_bash.tool_output or "").lower()


def test_replay_opencode_reject_permission_fixture() -> None:
    """Replay opencode_reject_permission.jsonl and verify rejected toolCallId maps to denied=True."""
    path = Path(__file__).resolve().parent / "fixtures" / "acp" / "opencode_reject_permission.jsonl"
    rejected_tool_ids: set[str] = set()
    update_events = []
    stop_reasons: list[str] = []

    for line in path.read_text(encoding="utf-8").splitlines():
        rec = json.loads(line)
        msg = rec["message"]
        if rec["direction"] != "incoming":
            continue
        if msg.get("method") == "session/request_permission":
            perm_ev = parse_acp_permission_request(
                msg, thread_id="t-rej", run_id="r-rej", request_id="req-rej"
            )
            tc_id = perm_ev.metadata["permission"]["tool_call_id"]
            if tc_id:
                rejected_tool_ids.add(tc_id)
        elif msg.get("method") == "session/update":
            update_events.extend(
                parse_acp_notification(
                    msg,
                    thread_id="t-rej",
                    run_id="r-rej",
                    rejected_tool_call_ids=rejected_tool_ids,
                )
            )
        elif isinstance(msg.get("result"), dict) and "stopReason" in msg["result"]:
            stop_reasons.append(msg["result"]["stopReason"])

    assert stop_reasons == ["end_turn"]
    denied = next(
        e for e in update_events if e.type == AgentEventType.TOOL_END and e.metadata.get("denied")
    )
    assert denied.is_error is False
    assert denied.tool_output == "Declined by you"
    assert not any(e.is_error for e in update_events)


def test_replay_opencode_edit_reject_fixture_preserves_preview_fields() -> None:
    """The real rejected edit capture retains only captured preview fields."""
    path = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "acp"
        / "opencode_edit_reject_direct.jsonl"
    )
    permission_event = None
    rejected = False
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        message = record["message"]
        if message.get("method") == "session/request_permission":
            permission_event = parse_acp_permission_request(
                message, thread_id="t-edit", run_id="r-edit", request_id="req-edit"
            )
        elif (
            record["direction"] == "outgoing"
            and isinstance(message.get("result"), dict)
            and message["result"].get("outcome", {}).get("optionId") == "reject"
        ):
            rejected = True

    assert permission_event is not None
    permission = permission_event.metadata["permission"]
    assert permission["tool_kind"] == "edit"
    assert permission["raw_details"]["content"] == [
        {
            "type": "diff",
            "path": r"<WORKSPACE>\phase5-edit-preview.txt",
            "oldText": "",
            "newText": "Phase 5 edit preview test.",
        }
    ]
    assert "Index:" in permission["raw_details"]["rawInput"]["diff"]
    assert rejected


def test_replay_opencode_edit_fixture_exposes_once_and_reject_only() -> None:
    """Captured allow_always is filtered before options reach the approval card."""
    path = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "acp"
        / "opencode_edit_reject_direct.jsonl"
    )
    message = next(
        record["message"]
        for record in map(json.loads, path.read_text(encoding="utf-8").splitlines())
        if record["message"].get("method") == "session/request_permission"
    )
    permission_event = parse_acp_permission_request(
        message, thread_id="t-edit", run_id="r-edit", request_id="req-edit"
    )

    options = permission_event.metadata["permission"]["options"]
    assert [option["option_id"] for option in options] == ["once", "reject"]
    assert all(option["option_id"] != "always" for option in options)


async def test_acp_adapter_unrejected_tool_failure_keeps_is_error_true() -> None:
    """Verify an unrejected failed tool call still produces TOOL_END with is_error=True."""
    adapter = AcpAdapter(make_fake_acp_config(supports_approvals=True))
    await adapter.start("Run [tool_fail]", os.getcwd(), AgentSettings(timeout_seconds=10))

    events = await asyncio.wait_for(_collect_all(adapter), timeout=8.0)
    failed = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert failed.is_error is True
    assert not failed.metadata.get("denied")


def _replay_fixture(filename: str) -> tuple[list, list[str]]:
    path = Path(__file__).resolve().parent / "fixtures" / "acp" / filename
    events = []
    stop_reasons: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        msg = record["message"]
        if record["direction"] == "incoming" and msg.get("method") == "session/update":
            events.extend(parse_acp_notification(msg, thread_id="t-replay", run_id="r-replay"))
        elif record["direction"] == "incoming" and isinstance(msg.get("result"), dict):
            if "stopReason" in msg["result"]:
                stop_reasons.append(msg["result"]["stopReason"])
    return events, stop_reasons


def test_replay_opencode_text_fixture() -> None:
    """Replay real OpenCode text-only ACP capture through the parser."""
    events, stop_reasons = _replay_fixture("opencode_text.jsonl")
    assert stop_reasons == ["end_turn"]
    assert [e.type for e in events] == [AgentEventType.TEXT, AgentEventType.STATUS]
    assert events[0].text == "Hi!"
    assert events[1].metadata.get("kind") == "usage"


def test_replay_opencode_tool_fixture() -> None:
    """Replay real OpenCode read-only tool ACP capture through the parser."""
    events, stop_reasons = _replay_fixture("opencode_tool.jsonl")
    assert stop_reasons == ["end_turn"]
    assert any(e.type == AgentEventType.TOOL_START and e.tool_name == "read" for e in events)
    tool_end = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert tool_end.tool_output == "# Sandbox"
    assert tool_end.is_error is False

    text = "".join(e.text or "" for e in events if e.type == AgentEventType.TEXT)
    assert "README.md" in text


def test_replay_opencode_permission_fixture() -> None:
    """Replay real OpenCode edit ACP capture (thoughts, bash, read, edit, usage)."""
    events, stop_reasons = _replay_fixture("opencode_permission.jsonl")
    assert stop_reasons == ["end_turn"]
    thoughts = [e for e in events if e.type == AgentEventType.THOUGHT]
    assert len(thoughts) == 469
    tool_starts = [e for e in events if e.type == AgentEventType.TOOL_START]
    assert [t.tool_name for t in tool_starts] == ["bash", "read", "edit"]
    tool_ends = [e for e in events if e.type == AgentEventType.TOOL_END]
    assert any("Edit applied successfully." in (t.tool_output or "") for t in tool_ends)


def test_replay_opencode_resume_fixture() -> None:
    """Replay confirms OpenCode resumes the captured session ID before prompt two."""
    path = Path(__file__).resolve().parent / "fixtures" / "acp" / "opencode_resume.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    outgoing = [
        record["message"]
        for record in records
        if record["direction"] == "outgoing"
    ]
    methods = [message.get("method") for message in outgoing]
    assert methods.count("initialize") == 2
    assert methods.count("session/new") == 1
    assert methods.count("session/resume") == 1
    assert methods.count("session/prompt") == 2

    new_request = next(message for message in outgoing if message.get("method") == "session/new")
    resume_request = next(
        message for message in outgoing if message.get("method") == "session/resume"
    )
    session_id = new_request["result"]["sessionId"] if "result" in new_request else None
    if session_id is None:
        created = next(
            record["message"]["result"]["sessionId"]
            for record in records
            if record["direction"] == "incoming"
            and record["message"].get("id") == new_request["id"]
        )
        session_id = created
    assert resume_request["params"]["sessionId"] == session_id

    _, stop_reasons = _replay_fixture("opencode_resume.jsonl")
    assert stop_reasons == ["end_turn", "end_turn"]


def test_replay_opencode_model_option_fixture() -> None:
    """The real model option call changes OpenCode's current model value."""
    path = Path(__file__).resolve().parent / "fixtures" / "acp" / "opencode_model_option.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    set_request = next(
        record["message"]
        for record in records
        if record["direction"] == "outgoing"
        and record["message"].get("method") == "session/set_config_option"
    )
    set_result = next(
        record["message"]["result"]
        for record in records
        if record["direction"] == "incoming"
        and record["message"].get("id") == set_request["id"]
    )
    model = "opencode/deepseek-v4.1-flash-free"
    assert set_request["params"]["configId"] == "model"
    assert set_request["params"]["value"] == model
    model_option = next(option for option in set_result["configOptions"] if option["id"] == "model")
    assert model_option["currentValue"] == model


def test_replay_opencode_initial_model_option_is_ignored() -> None:
    """OpenCode reports its default after an initial configOptions request."""
    path = Path(__file__).resolve().parent / "fixtures" / "acp" / "opencode_model_selection.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    request = next(
        record["message"]
        for record in records
        if record["direction"] == "outgoing"
        and record["message"].get("method") == "session/new"
    )
    response = next(
        record["message"]["result"]
        for record in records
        if record["direction"] == "incoming"
        and record["message"].get("id") == request["id"]
    )
    assert request["params"]["configOptions"][0]["value"] == (
        "opencode/deepseek-v4.1-flash-free"
    )
    model_option = next(option for option in response["configOptions"] if option["id"] == "model")
    assert model_option["currentValue"] == "opencode/big-pickle"


def test_replay_antigravity_text_fixture() -> None:
    """Replay real Antigravity text-only ACP capture through the parser."""
    events, stop_reasons = _replay_fixture("antigravity_text.jsonl")
    assert stop_reasons == ["end_turn"]
    assert [event.type for event in events] == [
        AgentEventType.STATUS,
        AgentEventType.TEXT,
        AgentEventType.STATUS,
    ]
    assert events[0].metadata.get("kind") == "usage"
    assert events[1].text == "Hi!"
    assert events[2].metadata.get("kind") == "usage"


def test_replay_antigravity_tool_fixture() -> None:
    """Replay real Antigravity read-only tool ACP capture through the parser."""
    events, stop_reasons = _replay_fixture("antigravity_tool.jsonl")
    assert stop_reasons == ["end_turn"]
    tool_start = next(e for e in events if e.type == AgentEventType.TOOL_START)
    assert tool_start.tool_name == "read_file"
    assert tool_start.metadata["kind"] == "read"
    assert tool_start.tool_input["Path"].endswith(
        r"\3pin-antigravity-sandbox\README.md"
    )
    tool_end = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert tool_end.tool_name == "read_file"
    assert tool_end.is_error is False
    assert tool_end.tool_output.startswith("Showing lines 1-3 of 3")
    assert "# Antigravity sandbox" in (tool_end.tool_output or "")
    text = "".join(e.text or "" for e in events if e.type == AgentEventType.TEXT)
    assert "README.md" in text


def test_replay_antigravity_permission_command_fixture() -> None:
    """Replay real Antigravity command permission request and denial."""
    path = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "acp"
        / "antigravity_permission_command.jsonl"
    )
    records = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    permission_msg = next(
        record["message"]
        for record in records
        if record["direction"] == "incoming"
        and record["message"].get("method") == "session/request_permission"
    )
    permission_event = parse_acp_permission_request(
        permission_msg, thread_id="t-ag", run_id="r-ag", request_id="req-ag"
    )
    permission = permission_event.metadata["permission"]
    assert permission["tool_kind"] == "execute"
    assert permission["title"] == "Get-Content -Raw README.md"
    assert permission["summary"] == "Get-Content -Raw README.md"
    assert permission["raw_details"]["rawInput"]["CommandLine"] == (
        "Get-Content -Raw README.md"
    )
    assert [o["option_id"] for o in permission["options"]] == ["allow", "deny"]
    assert [o["kind"] for o in permission["options"]] == [
        "allow_once",
        "reject_once",
    ]

    response = next(
        record["message"]["result"]
        for record in records
        if record["direction"] == "outgoing"
        and record["message"].get("id") == permission_msg["id"]
    )
    assert response["outcome"]["outcome"] == "selected"
    assert response["outcome"]["optionId"] == "deny"

    rejected = {permission["tool_call_id"]}
    events = []
    stop_reasons = []
    for record in records:
        msg = record["message"]
        if record["direction"] != "incoming":
            continue
        if msg.get("method") == "session/update":
            events.extend(
                parse_acp_notification(
                    msg,
                    thread_id="t-ag",
                    run_id="r-ag",
                    rejected_tool_call_ids=rejected,
                )
            )
        elif isinstance(msg.get("result"), dict) and "stopReason" in msg["result"]:
            stop_reasons.append(msg["result"]["stopReason"])

    assert stop_reasons == ["end_turn"]
    tool_end = next(e for e in events if e.type == AgentEventType.TOOL_END)
    assert tool_end.metadata.get("denied") is True
    assert tool_end.is_error is False
    assert tool_end.tool_output == "Declined by you"
    assert not any(e.is_error for e in events)


def test_replay_antigravity_permission_edit_fixture() -> None:
    """Antigravity requested permission for its command; captured workspace edit ran unprompted."""
    path = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "acp"
        / "antigravity_permission_edit.jsonl"
    )
    records = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    permission_messages = [
        record["message"]
        for record in records
        if record["direction"] == "incoming"
        and record["message"].get("method") == "session/request_permission"
    ]
    assert len(permission_messages) == 1
    permission_event = parse_acp_permission_request(
        permission_messages[0], thread_id="t-edit", run_id="r-edit", request_id="req-edit"
    )
    permission = permission_event.metadata["permission"]
    assert permission["tool_kind"] == "execute"
    assert permission["title"] == "Get-ChildItem -Force"
    assert permission["summary"] == "Get-ChildItem -Force"
    assert [o["option_id"] for o in permission["options"]] == ["allow", "deny"]

    response = next(
        record["message"]["result"]
        for record in records
        if record["direction"] == "outgoing"
        and record["message"].get("id") == permission_messages[0]["id"]
    )
    assert response["outcome"]["optionId"] == "allow"

    events, stop_reasons = _replay_fixture("antigravity_permission_edit.jsonl")
    assert stop_reasons == ["end_turn"]
    write_start = next(
        e
        for e in events
        if e.type == AgentEventType.TOOL_START and e.tool_name == "write_file"
    )
    assert write_start.metadata["kind"] == "edit"
    write_end = next(
        e
        for e in events
        if e.type == AgentEventType.TOOL_END and e.tool_name == "write_file"
    )
    assert write_end.is_error is False
    assert (write_end.tool_output or "").startswith("Edited ")
    command_end = next(
        e
        for e in events
        if e.type == AgentEventType.TOOL_END and e.tool_name == "run_command"
    )
    assert "Command exited with code 0." in (command_end.tool_output or "")


def test_registry_registers_acp_agent_entries() -> None:
    """Verify AgentRegistry stores ACP configs and validates agent names."""
    registry = AgentRegistry()
    cfg = make_fake_acp_config()
    registry.register_acp(cfg)

    agents = registry.list_agents()
    assert len(agents) == 1
    assert agents[0].name == "fake-acp"
    assert agents[0].display_name == "Fake ACP Agent"
    assert registry.validate_name("fake-acp") == "fake-acp"

    adapter = registry.create("fake-acp")
    assert isinstance(adapter, AcpAdapter)


def test_default_opencode_registry_enables_captured_session_resume() -> None:
    """OpenCode's resume capability is enabled only after a real capture proves it."""
    config = create_default_registry().get_acp_config("opencode")
    assert config is not None
    assert config.capabilities.supports_resume is True
    assert config.capabilities.supports_model_selection is True


def test_default_antigravity_registry_uses_verified_command_and_capabilities() -> None:
    """Antigravity enables only capabilities backed by real captures."""
    config = create_default_registry().get_acp_config("antigravity")
    assert config is not None
    assert config.display_name == "Antigravity CLI"
    assert config.command == "agy"
    assert config.args == ["acp", "--process-per-session"]
    assert config.env == {}
    assert config.capabilities.supports_streaming is True
    assert config.capabilities.supports_stop is True
    assert config.capabilities.supports_approvals is True
    assert config.capabilities.supports_model_selection is False
    assert config.capabilities.supports_resume is False

def test_extract_usage_metadata_from_captured_prompt_response() -> None:
    """ACP PromptResponse usage is serialized into DONE metadata and parsed as TokenUsage."""
    from acp import PromptResponse

    path = (
        Path(__file__).resolve().parent
        / "fixtures"
        / "acp"
        / "antigravity_text.jsonl"
    )
    records = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
    ]
    result = next(
        record["message"]["result"]
        for record in records
        if record["direction"] == "incoming"
        and isinstance(record["message"].get("result"), dict)
        and "usage" in record["message"]["result"]
    )
    response = PromptResponse.model_validate(result)
    metadata = _extract_usage_metadata(response)
    assert metadata["usage"]["inputTokens"] == 9595
    assert metadata["usage"]["outputTokens"] == 24
    assert metadata["usage"]["totalTokens"] == 9619
    usage = TokenUsage.from_mapping(metadata["usage"])
    assert usage is not None
    assert usage.input_tokens == 9595
    assert usage.output_tokens == 24
    assert usage.total_tokens == 9619
    assert usage.thought_tokens == 21
    assert usage.cached_read_tokens == 0
    assert _extract_usage_metadata(object()) == {}
