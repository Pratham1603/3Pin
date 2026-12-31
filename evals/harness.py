from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import stat
import tempfile
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from backend.app.agents import (
    AcpAdapter,
    FakeAdapter,
    create_default_registry,
)
from backend.app.agents.base import AgentAdapter
from backend.app.models import (
    AgentEventType,
    AgentSettings,
    RunTraceEvent,
    TokenUsage,
)
from backend.app.models.thread import utc_now
from backend.app.services.run_traces import derive_tool_calls
from backend.app.services.workspace import (
    WorkspaceValidationError,
    validate_workspace,
)
from evals.checks import run_checks
from evals.models import (
    EvalCheckResult,
    EvalOutcome,
    EvalRunResult,
    EvalTask,
)
from evals.policy import EvalPermissionPolicy

EVAL_AGENTS: frozenset[str] = frozenset({"fake", "opencode", "antigravity"})
GIT_TIMEOUT_SECONDS = 30.0
CLEANUP_TIMEOUT_SECONDS = 10.0


class EvalError(RuntimeError):
    """Raised when the eval harness cannot prepare or run a task."""


def results_dir(data_dir: Path | str) -> Path:
    """Return the directory where eval result JSON files are stored."""
    return Path(data_dir).expanduser().resolve() / "evals" / "results"


def save_eval_result(result: EvalRunResult, data_dir: Path | str) -> Path:
    """Persist one eval result JSON file under <data-dir>/evals/results/."""
    directory = results_dir(data_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{result.result_id}.json"
    temporary = directory / f".{result.result_id}.tmp"
    temporary.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    os.replace(temporary, path)
    return path


def load_eval_results(
    data_dir: Path | str, task_id: str | None = None
) -> list[EvalRunResult]:
    """Load persisted eval results sorted by completion time."""
    directory = results_dir(data_dir)
    if not directory.is_dir():
        return []
    results: list[EvalRunResult] = []
    for path in sorted(directory.glob("*.json")):
        try:
            result = EvalRunResult.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            continue
        if task_id is None or result.task_id == task_id:
            results.append(result)
    results.sort(key=lambda item: (item.completed_at, item.result_id))
    return results


def _pick_allowed_root(allowed_roots: list[str]) -> Path:
    for raw_root in allowed_roots:
        if not str(raw_root).strip():
            continue
        candidate = Path(os.path.expandvars(str(raw_root))).expanduser()
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.exists() and resolved.is_dir():
            return resolved
    raise EvalError(
        "No existing allowed workspace root configured for eval temp repositories."
    )


async def _run_git(repo: Path, *args: str, timeout: float = GIT_TIMEOUT_SECONDS) -> None:
    git_exe = shutil.which("git")
    if git_exe is None:
        raise EvalError("git executable was not found on PATH")
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    proc = await asyncio.create_subprocess_exec(
        git_exe,
        "-C",
        str(repo),
        *args,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError as exc:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        raise EvalError(f"git command timed out after {timeout}s") from exc
    if proc.returncode != 0:
        stderr = stderr_b.decode("utf-8", errors="replace").strip()
        raise EvalError(f"git {' '.join(args)} failed: {stderr}")


def _remove_tree(path: Path) -> None:
    def _handle_error(function, target, _exc_info) -> None:
        with contextlib.suppress(OSError):
            os.chmod(target, stat.S_IWRITE)
            function(target)

    if path.exists():
        shutil.rmtree(path, onerror=_handle_error)
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)


def _build_adapter(agent: str, policy: EvalPermissionPolicy) -> AgentAdapter:
    if agent == "fake":
        return FakeAdapter(step_delay=0.0)
    if agent not in EVAL_AGENTS:
        choices = ", ".join(sorted(EVAL_AGENTS))
        raise EvalError(f"Unknown eval agent '{agent}'. Choose one of: {choices}")
    registry = create_default_registry()
    config = registry.get_acp_config(agent)
    if config is None:
        raise EvalError(f"Agent '{agent}' is not an ACP agent")
    return AcpAdapter(config, permission_policy=policy)


async def run_eval_task(
    task: EvalTask,
    *,
    template_dir: Path | str,
    agent: str = "fake",
    allowed_roots: list[str],
    data_dir: Path | str,
) -> EvalRunResult:
    """Run one task in a disposable Git repo and persist its result JSON."""
    if agent not in EVAL_AGENTS:
        choices = ", ".join(sorted(EVAL_AGENTS))
        raise EvalError(f"Unknown eval agent '{agent}'. Choose one of: {choices}")
    root = _pick_allowed_root(allowed_roots)
    template = Path(template_dir).expanduser().resolve()
    if not template.is_dir():
        raise EvalError(f"Task template directory not found: {template}")

    temp_dir = Path(tempfile.mkdtemp(prefix="3pin-eval-", dir=str(root)))
    try:
        try:
            repo = validate_workspace(str(temp_dir), allowed_roots)
        except WorkspaceValidationError as exc:
            raise EvalError(f"Eval temp repository is outside allowed roots: {exc}") from exc
        if repo.resolve() != temp_dir.resolve():
            raise EvalError("Eval temp repository resolved unexpectedly")

        shutil.copytree(
            template,
            repo,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(".git"),
        )
        await _run_git(repo, "init")
        await _run_git(repo, "add", "-A")
        await _run_git(
            repo,
            "-c",
            "user.name=3PIN Evals",
            "-c",
            "user.email=evals@localhost",
            "commit",
            "-m",
            "Initial eval template",
            "--allow-empty",
        )

        policy = EvalPermissionPolicy(repo, task.allowed_commands)
        adapter = _build_adapter(agent, policy)
        settings = AgentSettings(timeout_seconds=max(1, int(task.timeout_seconds)))
        run_id = uuid4().hex
        started_at = utc_now()
        started_monotonic = perf_counter()
        events = []
        event_elapsed_ms: list[int] = []
        failure: str | None = None
        timed_out = False

        async def _execute() -> None:
            await adapter.start(
                task.prompt,
                str(repo),
                settings,
                thread_id=f"eval-{task.id}",
                run_id=run_id,
            )
            async for event in adapter.stream_events():
                events.append(event)
                event_elapsed_ms.append(
                    max(0, int((perf_counter() - started_monotonic) * 1000))
                )

        try:
            await asyncio.wait_for(
                _execute(), timeout=float(task.timeout_seconds) + 5.0
            )
        except TimeoutError:
            failure = f"Eval run timed out after {task.timeout_seconds:g}s"
            timed_out = True
        except Exception as exc:
            failure = str(exc) or type(exc).__name__
        finally:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    adapter.stop(), timeout=CLEANUP_TIMEOUT_SECONDS
                )
        duration_ms = max(0, int((perf_counter() - started_monotonic) * 1000))
        completed_at = utc_now()

        done_event = next(
            (event for event in reversed(events) if event.type == AgentEventType.DONE),
            None,
        )
        error_event = next(
            (event for event in reversed(events) if event.type == AgentEventType.ERROR),
            None,
        )
        done_metadata = done_event.metadata if done_event is not None else {}
        raw_stop_reason = (
            done_metadata.get("stop_reason") if isinstance(done_metadata, dict) else None
        )
        stop_reason = raw_stop_reason if isinstance(raw_stop_reason, str) else None
        token_usage = TokenUsage.from_mapping(
            done_metadata.get("usage") if isinstance(done_metadata, dict) else None
        )

        if failure is not None or timed_out:
            outcome = EvalOutcome.ERROR
            error = failure or "Eval run timed out"
        elif error_event is not None or (done_event is not None and done_event.is_error):
            outcome = EvalOutcome.ERROR
            error = (
                error_event.text
                if error_event is not None and error_event.text
                else "Agent reported an error"
            )
        elif done_event is None:
            outcome = EvalOutcome.ERROR
            error = "Agent finished without a DONE event"
        elif stop_reason in {"cancelled", "stopped"}:
            outcome = EvalOutcome.STOPPED
            error = None
        else:
            outcome = EvalOutcome.COMPLETED
            error = None

        trace_events = [
            RunTraceEvent(
                seq=index,
                elapsed_ms=event_elapsed_ms[index - 1],
                type=event.type,
                text=event.text,
                tool_name=event.tool_name,
                tool_input=event.tool_input,
                tool_output=event.tool_output,
                is_error=event.is_error,
                metadata=dict(event.metadata or {}),
            )
            for index, event in enumerate(events, start=1)
        ]
        tool_call_count = len(derive_tool_calls(trace_events))

        try:
            check_results: list[EvalCheckResult] = await run_checks(task, repo)
        except Exception as exc:
            check_results = [
                EvalCheckResult(
                    type=task.checks[0].type,
                    passed=False,
                    detail=f"Check harness error: {exc}",
                )
            ]

        passed = (
            outcome == EvalOutcome.COMPLETED
            and bool(check_results)
            and all(check.passed for check in check_results)
        )
        result = EvalRunResult(
            task_id=task.id,
            agent=agent,
            passed=passed,
            outcome=outcome,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
            tool_call_count=tool_call_count,
            token_usage=token_usage,
            stop_reason=stop_reason,
            error=error,
            checks=check_results,
        )
        save_eval_result(result, data_dir)
        return result
    finally:
        _remove_tree(temp_dir)
