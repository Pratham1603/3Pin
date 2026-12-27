import asyncio
import contextlib
import shutil
from pathlib import Path

from pydantic import BaseModel, Field

from backend.app.services.workspace import validate_workspace

DEFAULT_GIT_TIMEOUT_SECONDS = 15.0
DEFAULT_MAX_DIFF_BYTES = 200_000
DEFAULT_MAX_UNTRACKED_FILE_BYTES = 100 * 1024


class GitUnavailableError(RuntimeError):
    """Raised when the git executable is missing or times out."""


class GitDiffResult(BaseModel):
    """Read-only git status and diff snapshot for a thread workspace."""

    is_git_repo: bool
    diff: str = ""
    untracked_files: list[str] = Field(default_factory=list)
    untracked_previews: dict[str, str] = Field(default_factory=dict)
    untracked_skipped: dict[str, str] = Field(default_factory=dict)
    truncated: bool = False


async def _run_git(
    git_exe: str,
    workspace: Path,
    *args: str,
    timeout: float = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> tuple[int, str, str]:
    """Run a read-only git command with shell=False and a strict timeout."""
    proc = await asyncio.create_subprocess_exec(
        git_exe,
        "-C",
        str(workspace),
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError as exc:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        raise GitUnavailableError(f"git command timed out after {timeout}s") from exc

    return (
        proc.returncode or 0,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


async def get_git_diff(
    workspace: str,
    allowed_roots: list[str],
    *,
    base_commit: str | None = None,
    max_bytes: int = DEFAULT_MAX_DIFF_BYTES,
    max_untracked_file_bytes: int = DEFAULT_MAX_UNTRACKED_FILE_BYTES,
    timeout: float = DEFAULT_GIT_TIMEOUT_SECONDS,
) -> GitDiffResult:
    """Return read-only tracked diff and untracked files for a validated workspace."""
    workspace_path = validate_workspace(workspace, allowed_roots)

    git_exe = shutil.which("git")
    if git_exe is None:
        raise GitUnavailableError("git executable was not found on PATH")

    rc, inside_out, _ = await _run_git(
        git_exe,
        workspace_path,
        "rev-parse",
        "--is-inside-work-tree",
        timeout=timeout,
    )
    if rc != 0 or inside_out.strip().lower() != "true":
        return GitDiffResult(is_git_repo=False)

    head_rc, _, _ = await _run_git(
        git_exe,
        workspace_path,
        "rev-parse",
        "--verify",
        "HEAD",
        timeout=timeout,
    )

    diff_args = ["diff", "--no-color", "--no-ext-diff", "--no-textconv"]
    if head_rc == 0:
        diff_args.append(base_commit or "HEAD")

    _, diff_out, _ = await _run_git(git_exe, workspace_path, *diff_args, timeout=timeout)

    _, untracked_out, _ = await _run_git(
        git_exe,
        workspace_path,
        "ls-files",
        "--others",
        "--exclude-standard",
        timeout=timeout,
    )
    untracked_files = [line for line in untracked_out.splitlines() if line]

    untracked_previews: dict[str, str] = {}
    untracked_skipped: dict[str, str] = {}
    for relative_path in untracked_files:
        candidate = workspace_path / relative_path
        try:
            file_path = candidate.resolve(strict=True)
            file_path.relative_to(workspace_path)
            if not file_path.is_file():
                untracked_skipped[relative_path] = "Not a regular file."
                continue
            with file_path.open("rb") as file_handle:
                content = file_handle.read(max_untracked_file_bytes + 1)
        except (OSError, RuntimeError, ValueError):
            untracked_skipped[relative_path] = "Could not safely read this file."
            continue

        if len(content) > max_untracked_file_bytes:
            untracked_skipped[relative_path] = (
                f"File exceeds the {max_untracked_file_bytes}-byte preview limit."
            )
            continue
        if b"\x00" in content:
            untracked_skipped[relative_path] = "Binary files are not previewed."
            continue
        try:
            untracked_previews[relative_path] = content.decode("utf-8").replace(
                "\r\n", "\n"
            )
        except UnicodeDecodeError:
            untracked_skipped[relative_path] = (
                "Binary or non-UTF-8 files are not previewed."
            )

    truncated = False
    diff_bytes = diff_out.encode("utf-8", errors="replace")
    if len(diff_bytes) > max_bytes:
        truncated = True
        diff_out = diff_bytes[:max_bytes].decode("utf-8", errors="ignore")

    return GitDiffResult(
        is_git_repo=True,
        diff=diff_out,
        untracked_files=untracked_files,
        untracked_previews=untracked_previews,
        untracked_skipped=untracked_skipped,
        truncated=truncated,
    )
