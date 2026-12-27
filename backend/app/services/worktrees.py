import asyncio
import contextlib
import hashlib
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from backend.app.services.workspace import WorkspaceValidationError, validate_workspace

GIT_WORKTREE_TIMEOUT_SECONDS = 30.0


class WorktreeOperationError(RuntimeError):
    """Raised when a managed Git worktree cannot be created or removed safely."""


class DirtySourceRepositoryError(WorktreeOperationError):
    """Raised when the source repository has changes that cannot be copied safely."""


class DirtyWorktreeError(WorktreeOperationError):
    """Raised when deleting a thread would discard uncommitted worktree changes."""


@dataclass(frozen=True)
class ThreadWorkspace:
    """Resolved source and active worktree paths for a new thread."""

    source_workspace: Path
    workspace: Path
    mode: Literal["shared", "worktree"]
    notice: str | None = None
    worktree_path: Path | None = None
    worktree_repo: Path | None = None
    branch: str | None = None
    base_commit: str | None = None


async def _run_git(
    git_exe: str,
    cwd: Path,
    *args: str,
    timeout: float = GIT_WORKTREE_TIMEOUT_SECONDS,
) -> tuple[int, str, str]:
    """Run a bounded Git command without a shell and decode its output safely."""
    try:
        proc = await asyncio.create_subprocess_exec(
            git_exe,
            "-C",
            str(cwd),
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise WorktreeOperationError(f"Could not start Git: {exc}") from exc
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError as exc:
        with contextlib.suppress(ProcessLookupError, OSError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        raise WorktreeOperationError(f"git command timed out after {timeout:g}s") from exc
    return (
        proc.returncode or 0,
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


def _shared_workspace(source: Path, notice: str) -> ThreadWorkspace:
    return ThreadWorkspace(
        source_workspace=source,
        workspace=source,
        mode="shared",
        notice=notice,
    )


async def prepare_thread_workspace(
    workspace: str,
    thread_id: str,
    allowed_roots: list[str],
    worktree_root: str | None,
) -> ThreadWorkspace:
    """Create an isolated worktree when configured and safe; otherwise use shared workspace."""
    source = validate_workspace(workspace, allowed_roots)
    if not worktree_root:
        return _shared_workspace(
            source, "WORKTREE_ROOT is not configured; this thread uses the shared project folder."
        )

    git_exe = shutil.which("git")
    if git_exe is None:
        return _shared_workspace(source, "Git was not found; this thread uses the shared project folder.")

    rc, top_out, _ = await _run_git(git_exe, source, "rev-parse", "--show-toplevel")
    if rc != 0 or not top_out.strip():
        return _shared_workspace(
            source, "This project is not a Git repository; this thread uses the shared folder."
        )
    repo_root = Path(top_out.strip()).resolve()

    head_rc, head_out, _ = await _run_git(
        git_exe, repo_root, "rev-parse", "--verify", "HEAD"
    )
    if head_rc != 0 or not head_out.strip():
        return _shared_workspace(
            source, "This Git repository has no commit yet; this thread uses the shared folder."
        )
    base_commit = head_out.strip()

    status_rc, source_status, status_err = await _run_git(
        git_exe, repo_root, "status", "--porcelain", "--untracked-files=all"
    )
    if status_rc != 0:
        raise WorktreeOperationError(
            f"Could not check source repository status: {status_err.strip()}"
        )
    if source_status.strip():
        raise DirtySourceRepositoryError(
            "The source Git repository has uncommitted changes. Commit or stash them "
            "before creating an isolated thread worktree."
        )

    managed_root = Path(worktree_root).expanduser().resolve()
    resolved_allowed_roots = [Path(root).expanduser().resolve() for root in allowed_roots]
    if not any(managed_root.is_relative_to(root) for root in resolved_allowed_roots):
        raise WorkspaceValidationError(
            "WORKTREE_ROOT must be inside one of ALLOWED_WORKSPACE_ROOTS."
        )
    if managed_root.is_relative_to(repo_root):
        raise WorkspaceValidationError(
            "WORKTREE_ROOT must be outside the source Git repository."
        )
    if not re.fullmatch(r"[A-Za-z0-9_-]+", thread_id):
        raise WorktreeOperationError("Thread ID is not safe for a managed worktree path.")

    repo_key = hashlib.sha256(str(repo_root).casefold().encode("utf-8")).hexdigest()[:12]
    path = managed_root / repo_key / thread_id
    branch = f"3pin/thread/{thread_id}"
    if path.exists():
        raise WorktreeOperationError(f"Managed worktree path already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)

    add_rc, _, add_err = await _run_git(
        git_exe,
        repo_root,
        "worktree",
        "add",
        "-b",
        branch,
        str(path),
        base_commit,
    )
    if add_rc != 0:
        raise WorktreeOperationError(f"Could not create thread worktree: {add_err.strip()}")

    source_relative = source.relative_to(repo_root)
    active_workspace = path / source_relative
    if not active_workspace.is_dir():
        remove_rc, _, remove_err = await _run_git(
            git_exe, repo_root, "worktree", "remove", str(path)
        )
        if remove_rc != 0:
            raise WorktreeOperationError(
                "The selected project subfolder is absent at HEAD and the temporary "
                f"worktree could not be removed: {remove_err.strip()}"
            )
        return _shared_workspace(
            source,
            "The selected project subfolder is absent at HEAD; this thread uses the shared folder.",
        )

    return ThreadWorkspace(
        source_workspace=source,
        workspace=active_workspace,
        mode="worktree",
        worktree_path=path,
        worktree_repo=repo_root,
        branch=branch,
        base_commit=base_commit,
    )


async def remove_thread_worktree(worktree_path: str, worktree_repo: str) -> None:
    """Remove a clean managed worktree without deleting its branch or forcing cleanup."""
    path = Path(worktree_path).expanduser().resolve()
    repo = Path(worktree_repo).expanduser().resolve()
    if not path.exists():
        raise WorktreeOperationError(
            f"Managed worktree folder is missing: {path}. Resolve it manually before deleting the thread."
        )
    git_exe = shutil.which("git")
    if git_exe is None:
        raise WorktreeOperationError("Git was not found; the managed worktree was preserved.")

    status_rc, worktree_status, status_err = await _run_git(
        git_exe, path, "status", "--porcelain", "--untracked-files=all"
    )
    if status_rc != 0:
        raise WorktreeOperationError(
            f"Could not check managed worktree status: {status_err.strip()}"
        )
    if worktree_status.strip():
        raise DirtyWorktreeError(
            "This thread worktree has uncommitted changes. Commit or copy them elsewhere "
            "before deleting the thread; the worktree has been preserved."
        )

    remove_rc, _, remove_err = await _run_git(
        git_exe, repo, "worktree", "remove", str(path)
    )
    if remove_rc != 0:
        raise WorktreeOperationError(
            f"Could not remove managed worktree: {remove_err.strip()}"
        )
