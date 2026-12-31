import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import backend.app.agents as agents_pkg
from backend.app.agents import (
    AcpAdapter,
    AcpAgentConfig,
    AgentCapabilities,
    create_default_registry,
)
from backend.app.agents.acp_adapter import PermissionPolicyDecision
from backend.app.config import Settings
from backend.app.models import AgentEventType, AgentSettings, Thread
from evals.checks import run_checks, run_single_check
from evals.cli import main
from evals.harness import (
    EvalError,
    load_eval_results,
    results_dir,
    run_eval_task,
    save_eval_result,
)
from evals.loader import EvalTaskError, get_task, load_task, load_tasks
from evals.models import (
    EvalCheck,
    EvalCheckType,
    EvalOutcome,
    EvalRunResult,
    EvalTask,
    EVAL_COMMAND_ALLOWLIST,
)
from evals.policy import EvalPermissionPolicy

REPO_ROOT = Path(__file__).resolve().parents[2]
TASKS_DIR = REPO_ROOT / "evals" / "tasks"
FAKE_ACP_SCRIPT = str(
    Path(__file__).resolve().parent / "fixtures" / "fake_acp_agent.py"
)


def _fake_acp_config() -> AcpAgentConfig:
    return AcpAgentConfig(
        id="fake-acp",
        display_name="Fake ACP Agent",
        command=sys.executable,
        args=[FAKE_ACP_SCRIPT],
        capabilities=AgentCapabilities(
            supports_streaming=True,
            supports_stop=True,
            supports_approvals=True,
        ),
        init_timeout_seconds=10.0,
        stop_timeout_seconds=2.0,
        approval_timeout_seconds=10.0,
    )


def _write_task(
    root: Path,
    task_id: str,
    *,
    task_payload: dict,
    template_files: dict[str, str] | None = None,
) -> Path:
    task_dir = root / task_id
    (task_dir / "template").mkdir(parents=True, exist_ok=True)
    (task_dir / "task.json").write_text(
        json.dumps(task_payload), encoding="utf-8"
    )
    for relative, content in (template_files or {"README.md": "template\n"}).items():
        target = task_dir / "template" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return task_dir


def test_sample_eval_tasks_load_and_validate() -> None:
    """Bundled eval tasks load in id order with valid templates and checks."""
    tasks = load_tasks(TASKS_DIR)
    assert [task.id for task in tasks] == [
        "create-result-file",
        "template-smoke",
    ]
    smoke = get_task(TASKS_DIR, "template-smoke")
    assert smoke.title
    assert smoke.prompt
    assert {check.type for check in smoke.checks} == {
        EvalCheckType.FILE_EXISTS,
        EvalCheckType.FILE_CONTAINS,
        EvalCheckType.COMMAND_EXIT_CODE,
    }
    for task in tasks:
        assert (TASKS_DIR / task.id / "template").is_dir()
    assert "python" in EVAL_COMMAND_ALLOWLIST


def test_task_loader_rejects_mismatched_ids_and_path_traversal(tmp_path: Path) -> None:
    """Invalid task layouts and task ids outside the tasks directory are rejected."""
    root = tmp_path / "tasks"
    _write_task(
        root,
        "wrong-dir",
        task_payload={
            "id": "other-id",
            "title": "Mismatch",
            "prompt": "Do something",
            "checks": [{"type": "file_exists", "path": "README.md"}],
        },
    )
    with pytest.raises(EvalTaskError, match="does not match its directory"):
        load_task(root / "wrong-dir")

    with pytest.raises(EvalTaskError, match="Invalid task id"):
        get_task(root, "../escape")
    with pytest.raises(EvalTaskError, match="Task definition not found"):
        get_task(root, "missing")

    missing_template = tmp_path / "tasks" / "no-template"
    missing_template.mkdir(parents=True)
    (missing_template / "task.json").write_text(
        json.dumps(
            {
                "id": "no-template",
                "title": "Missing template",
                "prompt": "Do something",
                "checks": [{"type": "file_exists", "path": "README.md"}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(EvalTaskError, match="template directory not found"):
        load_task(missing_template)


def test_eval_models_validate_check_and_command_fields() -> None:
    """Check types require their fields and command checks use the fixed allowlist."""
    with pytest.raises(ValidationError):
        EvalCheck(type=EvalCheckType.FILE_EXISTS)
    with pytest.raises(ValidationError):
        EvalCheck(type=EvalCheckType.FILE_CONTAINS, path="a.txt")
    with pytest.raises(ValidationError):
        EvalCheck(type=EvalCheckType.COMMAND_EXIT_CODE, command=["sh", "-c", "echo hi"])
    with pytest.raises(ValidationError):
        EvalCheck(type=EvalCheckType.COMMAND_EXIT_CODE, command=["python", ""])
    with pytest.raises(ValidationError):
        EvalTask(
            id="bad-command",
            title="Bad",
            prompt="Prompt",
            allowed_commands=["  "],
            checks=[EvalCheck(type=EvalCheckType.FILE_EXISTS, path="README.md")],
        )
    assert EvalCheck(
        type=EvalCheckType.COMMAND_EXIT_CODE,
        command=["python", "-c", "print('ok')"],
    ).expected_exit_code == 0


async def test_checks_file_exists_contains_and_path_escape(tmp_path: Path) -> None:
    """File checks read only inside the eval repo and report missing/escaping paths."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("hello eval\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("outside\n", encoding="utf-8")

    exists_ok = await run_single_check(
        EvalCheck(type=EvalCheckType.FILE_EXISTS, path="README.md"), repo
    )
    assert exists_ok.passed is True

    exists_missing = await run_single_check(
        EvalCheck(type=EvalCheckType.FILE_EXISTS, path="MISSING.md"), repo
    )
    assert exists_missing.passed is False
    assert "not found" in exists_missing.detail

    contains_ok = await run_single_check(
        EvalCheck(type=EvalCheckType.FILE_CONTAINS, path="README.md", contains="eval"),
        repo,
    )
    assert contains_ok.passed is True

    contains_missing = await run_single_check(
        EvalCheck(
            type=EvalCheckType.FILE_CONTAINS, path="README.md", contains="absent"
        ),
        repo,
    )
    assert contains_missing.passed is False

    for relative in ("../secret.txt", str(tmp_path / "secret.txt"), "."):
        escaped = await run_single_check(
            EvalCheck(type=EvalCheckType.FILE_EXISTS, path=relative), repo
        )
        assert escaped.passed is False
        assert "escapes" in escaped.detail or "relative" in escaped.detail


async def test_command_exit_code_check_runs_in_repo_cwd_and_times_out(tmp_path: Path) -> None:
    """Command checks run with shell=False in the repo cwd and enforce timeout/exit code."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "marker.txt").write_text("present\n", encoding="utf-8")

    cwd_check = EvalCheck(
        type=EvalCheckType.COMMAND_EXIT_CODE,
        command=[
            "python",
            "-c",
            "import pathlib, sys; sys.exit(0 if pathlib.Path('marker.txt').is_file() and pathlib.Path.cwd() == pathlib.Path(r'"
            + str(repo.resolve())
            + "') else 7)",
        ],
        expected_exit_code=0,
    )
    result = await run_single_check(cwd_check, repo)
    assert result.passed is True
    assert "exit code 0" in result.detail

    failing = await run_single_check(
        EvalCheck(
            type=EvalCheckType.COMMAND_EXIT_CODE,
            command=["python", "-c", "import sys; sys.exit(3)"],
            expected_exit_code=0,
        ),
        repo,
    )
    assert failing.passed is False
    assert "exit code 3" in failing.detail

    timed_out = await run_single_check(
        EvalCheck(
            type=EvalCheckType.COMMAND_EXIT_CODE,
            command=["python", "-c", "import time; time.sleep(5)"],
            timeout_seconds=0.2,
        ),
        repo,
    )
    assert timed_out.passed is False
    assert "timed out" in timed_out.detail


async def test_run_checks_preserves_task_order(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.txt").write_text("alpha\n", encoding="utf-8")
    task = EvalTask(
        id="order",
        title="Order",
        prompt="Check files",
        checks=[
            EvalCheck(type=EvalCheckType.FILE_EXISTS, path="a.txt"),
            EvalCheck(type=EvalCheckType.FILE_EXISTS, path="missing.txt"),
            EvalCheck(type=EvalCheckType.FILE_CONTAINS, path="a.txt", contains="alpha"),
        ],
    )
    results = await run_checks(task, repo)
    assert [result.passed for result in results] == [True, False, True]


def test_eval_policy_edit_requires_all_targets_inside_repo(tmp_path: Path) -> None:
    """Eval edit/write requests approve only when every target resolves inside the repo."""
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    policy = EvalPermissionPolicy(repo, ["git status --short"])

    assert policy.evaluate(
        None,
        {"tool_kind": "edit", "file_paths": ["README.md"]},
        str(repo),
    ).decision == "approve"
    nested = repo / "src" / "app.py"
    assert policy.evaluate(
        None,
        {"tool_kind": "write", "file_paths": ["src/app.py", str(nested)]},
        str(repo),
    ).decision == "approve"

    denied_payloads = [
        {"tool_kind": "edit", "file_paths": [str(outside)]},
        {"tool_kind": "edit", "file_paths": ["../outside.txt"]},
        {"tool_kind": "edit", "file_paths": ["README.md", str(outside)]},
        {"tool_kind": "edit", "file_paths": ["."]},
        {"tool_kind": "edit", "file_paths": []},
        {"tool_kind": "edit"},
        {"tool_kind": "edit", "file_paths": [123]},
        {"tool_kind": "read", "file_paths": ["README.md"]},
        {"tool_kind": "fetch", "file_paths": ["README.md"]},
        {"tool_kind": "", "file_paths": ["README.md"]},
    ]
    for payload in denied_payloads:
        decision = policy.evaluate(None, payload, str(repo))
        assert decision.decision == "decline", payload
        assert decision.reason

    wrong_workspace = policy.evaluate(
        None,
        {"tool_kind": "edit", "file_paths": ["README.md"]},
        str(tmp_path),
    )
    assert wrong_workspace.decision == "decline"
    assert "workspace" in wrong_workspace.reason


def test_eval_policy_rejects_symlink_escape(tmp_path: Path) -> None:
    """A symlink inside the eval repo pointing outside is denied."""
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    link = repo / "link.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlinks unavailable on this platform: {exc}")

    policy = EvalPermissionPolicy(repo, [])
    decision = policy.evaluate(
        None,
        {"tool_kind": "edit", "file_paths": ["link.txt", "README.md"]},
        str(repo),
    )
    assert decision.decision == "decline"
    assert "outside" in decision.reason


def test_eval_policy_commands_are_exact_and_reject_shell_metacharacters(
    tmp_path: Path,
) -> None:
    """Commands approve only exact allowed argv strings without shell metacharacters."""
    repo = tmp_path / "repo"
    repo.mkdir()
    dangerous = [
        "git status --short; rm -rf .",
        "git status --short && whoami",
        "git status --short || whoami",
        "git status --short | more",
        "git status --short > out.txt",
        "git status --short < in.txt",
        "git status --short\nwhoami",
        "git status --short `id`",
        "git status --short $(id)",
    ]
    allowed = ["git status --short", "python -V", *dangerous]
    policy = EvalPermissionPolicy(repo, allowed)

    approve_cases = [
        (SimpleNamespace(raw_input={"command": "git status --short"}), {"tool_kind": "execute"}),
        (SimpleNamespace(raw_input={"CommandLine": "python -V"}), {"tool_kind": "execute"}),
        (None, {"tool_kind": "execute", "raw_details": {"rawInput": {"command": "git status --short"}}}),
        (None, {"tool_kind": "execute", "raw_details": {"rawInput": {"CommandLine": "python -V"}}}),
    ]
    for tool_call, payload in approve_cases:
        decision = policy.evaluate(tool_call, payload, str(repo))
        assert decision.decision == "approve", payload
        assert decision.reason

    deny_cases = [
        (SimpleNamespace(raw_input={"command": "git status"}), {"tool_kind": "execute"}),
        (SimpleNamespace(raw_input={"command": "git status --short --branch"}), {"tool_kind": "execute"}),
        (SimpleNamespace(raw_input={}), {"tool_kind": "execute"}),
        (None, {"tool_kind": "execute"}),
        (None, {"tool_kind": "execute", "raw_details": {"rawInput": {"command": ""}}}),
        (SimpleNamespace(raw_input={"command": "git status --short"}), {"tool_kind": "read"}),
    ]
    for dangerous_command in dangerous:
        deny_cases.append(
            (
                SimpleNamespace(raw_input={"command": dangerous_command}),
                {"tool_kind": "execute"},
            )
        )
    for tool_call, payload in deny_cases:
        decision = policy.evaluate(tool_call, payload, str(repo))
        assert decision.decision == "decline", (tool_call, payload)
        assert decision.reason

    mismatch = policy.evaluate(
        SimpleNamespace(raw_input={"command": "git status --short"}),
        {"tool_kind": "execute"},
        str(tmp_path),
    )
    assert mismatch.decision == "decline"


async def test_acp_adapter_eval_policy_approves_once_and_never_always(tmp_path: Path) -> None:
    """The eval policy hook answers ACP permission requests independently with once options."""
    repo = tmp_path / "repo"
    repo.mkdir()
    policy = EvalPermissionPolicy(repo, ["echo step1"])
    adapter = AcpAdapter(_fake_acp_config(), permission_policy=policy)

    try:
        await adapter.start(
            "[ask2]",
            str(repo),
            AgentSettings(timeout_seconds=10),
            thread_id="eval-policy",
            run_id="run-policy",
        )
        events = await asyncio.wait_for(_collect_events(adapter), timeout=15.0)
    finally:
        await adapter.stop()

    text = "".join(event.text or "" for event in events if event.type == AgentEventType.TEXT)
    assert "Decisions: once, once" in text
    assert "always" not in text.lower()

    permission_events = [
        event for event in events if event.type == AgentEventType.PERMISSION_REQUEST
    ]
    assert len(permission_events) == 2
    assert all(event.metadata.get("eval_policy") is True for event in permission_events)
    for event in permission_events:
        options = event.metadata["permission"]["options"]
        assert [option["kind"] for option in options] == ["allow_once", "reject_once"]
        assert all(option["kind"] != "allow_always" for option in options)

    policy_events = [
        event
        for event in events
        if event.type == AgentEventType.STATUS
        and (event.metadata or {}).get("policy") == "eval"
    ]
    assert len(policy_events) == 2
    assert [event.metadata["decision"] for event in policy_events] == [
        "approve",
        "approve",
    ]
    assert len({event.metadata["request_id"] for event in policy_events}) == 2
    assert all(event.metadata["reason"] for event in policy_events)


async def test_acp_adapter_eval_policy_denies_disallowed_requests(tmp_path: Path) -> None:
    """Disallowed commands are rejected via reject_once without pending approvals."""
    repo = tmp_path / "repo"
    repo.mkdir()
    policy = EvalPermissionPolicy(repo, [])
    adapter = AcpAdapter(_fake_acp_config(), permission_policy=policy)

    try:
        await adapter.start(
            "[ask]",
            str(repo),
            AgentSettings(timeout_seconds=10),
            thread_id="eval-deny",
            run_id="run-deny",
        )
        events = await asyncio.wait_for(_collect_events(adapter), timeout=15.0)
    finally:
        await adapter.stop()

    text = "".join(event.text or "" for event in events if event.type == AgentEventType.TEXT)
    assert "Permission outcome: selected option=reject" in text
    deny_status = next(
        event
        for event in events
        if event.type == AgentEventType.STATUS
        and (event.metadata or {}).get("policy") == "eval"
    )
    assert deny_status.metadata["decision"] == "decline"
    assert "not in the task allowed_commands" in deny_status.metadata["reason"]


class _RaisingPolicy:
    def evaluate(self, tool_call, payload, workspace):
        raise RuntimeError("boom")


async def test_acp_adapter_policy_errors_fail_closed(tmp_path: Path) -> None:
    """Policy exceptions decline the permission request instead of crashing the run."""
    repo = tmp_path / "repo"
    repo.mkdir()
    adapter = AcpAdapter(_fake_acp_config(), permission_policy=_RaisingPolicy())

    try:
        await adapter.start(
            "[ask]",
            str(repo),
            AgentSettings(timeout_seconds=10),
            thread_id="eval-error",
            run_id="run-error",
        )
        events = await asyncio.wait_for(_collect_events(adapter), timeout=15.0)
    finally:
        await adapter.stop()

    text = "".join(event.text or "" for event in events if event.type == AgentEventType.TEXT)
    assert "option=reject" in text
    status = next(
        event
        for event in events
        if event.type == AgentEventType.STATUS
        and (event.metadata or {}).get("policy") == "eval"
    )
    assert status.metadata["decision"] == "decline"
    assert "permission policy error" in status.metadata["reason"]


async def _collect_events(adapter: AcpAdapter):
    return [event async for event in adapter.stream_events()]


async def test_eval_harness_runs_fake_agent_git_repo_checks_and_cleanup(
    tmp_path: Path,
) -> None:
    """FakeAdapter eval runs in a disposable Git repo, saves JSON, and cleans up."""
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    sentinel = sandbox / "keep-me.txt"
    sentinel.write_text("user file\n", encoding="utf-8")
    data_dir = tmp_path / "data"
    task = get_task(TASKS_DIR, "template-smoke")

    result = await run_eval_task(
        task,
        template_dir=TASKS_DIR / task.id / "template",
        agent="fake",
        allowed_roots=[str(sandbox)],
        data_dir=data_dir,
    )

    assert result.task_id == "template-smoke"
    assert result.agent == "fake"
    assert result.passed is True
    assert result.outcome == EvalOutcome.COMPLETED
    assert result.duration_ms >= 0
    assert result.tool_call_count == 1
    assert result.token_usage is None
    assert result.error is None
    assert [check.passed for check in result.checks] == [True, True, True]
    assert result.checks[2].detail.startswith("exit code 0")

    saved = results_dir(data_dir) / f"{result.result_id}.json"
    assert saved.is_file()
    persisted = json.loads(saved.read_text(encoding="utf-8"))
    assert persisted["task_id"] == "template-smoke"
    assert persisted["passed"] is True
    assert load_eval_results(data_dir, task_id="template-smoke") == [result]
    assert load_eval_results(data_dir, task_id="other") == []

    assert sentinel.read_text(encoding="utf-8") == "user file\n"
    assert sorted(path.name for path in sandbox.iterdir()) == ["keep-me.txt"]


async def test_eval_harness_failing_checks_and_agent_error_are_persisted(
    tmp_path: Path,
) -> None:
    """Failed checks and adapter errors produce failed results and still clean temp repos."""
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    data_dir = tmp_path / "data"
    create_task = get_task(TASKS_DIR, "create-result-file")
    failed_check = await run_eval_task(
        create_task,
        template_dir=TASKS_DIR / create_task.id / "template",
        agent="fake",
        allowed_roots=[str(sandbox)],
        data_dir=data_dir,
    )
    assert failed_check.passed is False
    assert failed_check.outcome == EvalOutcome.COMPLETED
    assert [check.passed for check in failed_check.checks] == [False, False]
    assert failed_check.error is None

    template = tmp_path / "error-template"
    template.mkdir()
    (template / "README.md").write_text("template\n", encoding="utf-8")
    error_task = EvalTask(
        id="agent-error",
        title="Agent error",
        prompt="Please [error] now",
        checks=[EvalCheck(type=EvalCheckType.FILE_EXISTS, path="README.md")],
        timeout_seconds=30,
    )
    failed_run = await run_eval_task(
        error_task,
        template_dir=template,
        agent="fake",
        allowed_roots=[str(sandbox)],
        data_dir=data_dir,
    )
    assert failed_run.passed is False
    assert failed_run.outcome == EvalOutcome.ERROR
    assert "Simulated FakeAdapter error" in (failed_run.error or "")
    assert list(sandbox.iterdir()) == []
    assert len(load_eval_results(data_dir)) == 2


async def test_eval_harness_validates_root_template_and_agent(tmp_path: Path) -> None:
    """The harness requires an allowed root, template dir, and known agent name."""
    task = get_task(TASKS_DIR, "template-smoke")
    data_dir = tmp_path / "data"
    template = TASKS_DIR / task.id / "template"

    with pytest.raises(EvalError, match="No existing allowed workspace root"):
        await run_eval_task(
            task,
            template_dir=template,
            agent="fake",
            allowed_roots=[],
            data_dir=data_dir,
        )
    with pytest.raises(EvalError, match="template directory not found"):
        await run_eval_task(
            task,
            template_dir=tmp_path / "missing-template",
            agent="fake",
            allowed_roots=[str(tmp_path)],
            data_dir=data_dir,
        )
    with pytest.raises(EvalError, match="Unknown eval agent"):
        await run_eval_task(
            task,
            template_dir=template,
            agent="not-an-agent",
            allowed_roots=[str(tmp_path)],
            data_dir=data_dir,
        )


def test_eval_result_save_and_load_round_trip(tmp_path: Path) -> None:
    """Results are stored atomically as JSON files under <data-dir>/evals/results/."""
    result = EvalRunResult(
        task_id="round-trip",
        agent="fake",
        passed=True,
        outcome=EvalOutcome.COMPLETED,
    )
    path = save_eval_result(result, tmp_path / "data")
    assert path == results_dir(tmp_path / "data") / f"{result.result_id}.json"
    loaded = load_eval_results(tmp_path / "data")
    assert loaded == [result]
    (path.parent / "ignored.json").write_text("not-json", encoding="utf-8")
    assert load_eval_results(tmp_path / "data") == [result]


def test_eval_cli_list_run_and_compare(tmp_path: Path, capsys) -> None:
    """CLI lists tasks, runs FakeAdapter evals, and prints comparison rows."""
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    data_dir = tmp_path / "data"

    assert main(["--list", "--tasks-dir", str(TASKS_DIR)]) == 0
    listed = capsys.readouterr().out
    assert "template-smoke" in listed
    assert "create-result-file" in listed

    exit_code = main(
        [
            "template-smoke",
            "--agent",
            "fake",
            "--allowed-root",
            str(sandbox),
            "--data-dir",
            str(data_dir),
            "--tasks-dir",
            str(TASKS_DIR),
        ]
    )
    assert exit_code == 0
    result_payload = json.loads(capsys.readouterr().out)
    assert result_payload["task_id"] == "template-smoke"
    assert result_payload["passed"] is True

    assert (
        main(
            [
                "template-smoke",
                "--compare",
                "--data-dir",
                str(data_dir),
                "--tasks-dir",
                str(TASKS_DIR),
            ]
        )
        == 0
    )
    compared = capsys.readouterr().out
    assert "agent\tpassed\toutcome" in compared
    assert "fake\tpass\tcompleted" in compared

    assert (
        main(
            [
                "create-result-file",
                "--compare",
                "--data-dir",
                str(data_dir),
                "--tasks-dir",
                str(TASKS_DIR),
            ]
        )
        == 0
    )
    assert "No stored results" in capsys.readouterr().out

    assert (
        main(
            [
                "missing-task",
                "--allowed-root",
                str(sandbox),
                "--data-dir",
                str(data_dir),
                "--tasks-dir",
                str(TASKS_DIR),
            ]
        )
        == 2
    )
    assert "error:" in capsys.readouterr().err


def test_eval_permission_mode_is_not_exposed_in_app_config_or_registry() -> None:
    """Eval policy stays an internal harness hook, absent from models, env, and UI config."""
    assert "EvalPermissionPolicy" not in dir(agents_pkg)
    for model in (Settings, AgentSettings, Thread):
        field_names = set(model.model_fields)
        assert not any("eval" in name or "permission_policy" in name for name in field_names)

    for agent in ("fake", "opencode", "antigravity"):
        adapter = create_default_registry().create(agent)
        if isinstance(adapter, AcpAdapter):
            assert adapter._permission_policy is None
