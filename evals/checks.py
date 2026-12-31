import asyncio
import contextlib
import shutil
import sys
from pathlib import Path

from evals.models import EvalCheck, EvalCheckResult, EvalCheckType, EvalTask

MAX_CHECK_OUTPUT_CHARS = 2000


def _safe_repo_path(repo_root: Path, relative_path: str) -> Path:
    candidate = Path(relative_path).expanduser()
    if candidate.is_absolute():
        raise ValueError("check path must be relative to the eval repository")
    resolved = (repo_root / candidate).resolve(strict=False)
    if resolved == repo_root or not resolved.is_relative_to(repo_root):
        raise ValueError("check path escapes the eval repository")
    return resolved


def _resolve_command(argv: list[str]) -> list[str]:
    executable_name = argv[0]
    if executable_name in {"python", "python3"}:
        executable = sys.executable
    else:
        executable = shutil.which(executable_name) or ""
    if not executable or not Path(executable).is_file():
        raise FileNotFoundError(f"check executable not found: {executable_name}")
    return [executable, *argv[1:]]


async def _run_check_command(check: EvalCheck, repo_root: Path) -> tuple[int, str]:
    assert check.command is not None
    argv = _resolve_command(check.command)
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(repo_root),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            proc.communicate(), timeout=check.timeout_seconds
        )
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        raise
    combined = "\n".join(
        part
        for part in (
            stdout_b.decode("utf-8", errors="replace").strip(),
            stderr_b.decode("utf-8", errors="replace").strip(),
        )
        if part
    )
    return proc.returncode or 0, combined[:MAX_CHECK_OUTPUT_CHARS]


async def run_single_check(check: EvalCheck, repo_root: Path) -> EvalCheckResult:
    """Evaluate one file or command check safely inside repo_root."""
    if check.type == EvalCheckType.FILE_EXISTS:
        assert check.path is not None
        try:
            candidate = _safe_repo_path(repo_root, check.path)
        except ValueError as exc:
            return EvalCheckResult(type=check.type, passed=False, detail=str(exc))
        if candidate.is_file():
            return EvalCheckResult(
                type=check.type, passed=True, detail=f"file exists: {check.path}"
            )
        return EvalCheckResult(
            type=check.type, passed=False, detail=f"file not found: {check.path}"
        )

    if check.type == EvalCheckType.FILE_CONTAINS:
        assert check.path is not None and check.contains is not None
        try:
            candidate = _safe_repo_path(repo_root, check.path)
        except ValueError as exc:
            return EvalCheckResult(type=check.type, passed=False, detail=str(exc))
        if not candidate.is_file():
            return EvalCheckResult(
                type=check.type, passed=False, detail=f"file not found: {check.path}"
            )
        try:
            content = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return EvalCheckResult(
                type=check.type, passed=False, detail=f"could not read file: {exc}"
            )
        if check.contains in content:
            return EvalCheckResult(
                type=check.type,
                passed=True,
                detail=f"expected text found in {check.path}",
            )
        return EvalCheckResult(
            type=check.type,
            passed=False,
            detail=f"expected text not found in {check.path}",
        )

    if check.type == EvalCheckType.COMMAND_EXIT_CODE:
        assert check.command is not None
        try:
            returncode, output = await _run_check_command(check, repo_root)
        except TimeoutError:
            return EvalCheckResult(
                type=check.type,
                passed=False,
                detail=f"command timed out after {check.timeout_seconds:g}s",
            )
        except (OSError, ValueError, FileNotFoundError) as exc:
            return EvalCheckResult(type=check.type, passed=False, detail=str(exc))
        passed = returncode == check.expected_exit_code
        detail = f"exit code {returncode} (expected {check.expected_exit_code})"
        if output:
            detail = f"{detail}: {output}"
        return EvalCheckResult(type=check.type, passed=passed, detail=detail)

    return EvalCheckResult(
        type=check.type, passed=False, detail="unsupported check type"
    )


async def run_checks(task: EvalTask, repo_root: Path) -> list[EvalCheckResult]:
    """Run every check in task order against the prepared eval repository."""
    results: list[EvalCheckResult] = []
    for check in task.checks:
        results.append(await run_single_check(check, repo_root))
    return results
