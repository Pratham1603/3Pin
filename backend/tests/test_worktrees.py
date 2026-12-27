import subprocess
from pathlib import Path

import pytest

from backend.app.services import (
    DirtySourceRepositoryError,
    DirtyWorktreeError,
    WorkspaceValidationError,
    prepare_thread_workspace,
    remove_thread_worktree,
)


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
        shell=False,
    )
    return result.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "initial")


async def test_prepare_and_remove_clean_thread_worktree(tmp_path: Path) -> None:
    repo = tmp_path / "source"
    _init_repo(repo)
    managed = tmp_path / "managed-worktrees"

    binding = await prepare_thread_workspace(
        str(repo), "thread-1", [str(tmp_path)], str(managed)
    )

    assert binding.mode == "worktree"
    assert binding.source_workspace == repo.resolve()
    assert binding.workspace == binding.worktree_path
    assert binding.worktree_path is not None and binding.worktree_path.is_dir()
    assert binding.worktree_repo == repo.resolve()
    assert binding.branch == "3pin/thread/thread-1"
    assert binding.base_commit == _git(repo, "rev-parse", "HEAD")

    await remove_thread_worktree(str(binding.worktree_path), str(binding.worktree_repo))

    assert not binding.worktree_path.exists()
    assert _git(repo, "branch", "--list", binding.branch)


async def test_dirty_source_repository_refuses_worktree_creation(tmp_path: Path) -> None:
    repo = tmp_path / "source"
    _init_repo(repo)
    (repo / "README.md").write_text("uncommitted\n", encoding="utf-8")

    with pytest.raises(DirtySourceRepositoryError, match="uncommitted changes"):
        await prepare_thread_workspace(
            str(repo), "thread-2", [str(tmp_path)], str(tmp_path / "managed")
        )


async def test_dirty_worktree_is_preserved_on_remove(tmp_path: Path) -> None:
    repo = tmp_path / "source"
    _init_repo(repo)
    binding = await prepare_thread_workspace(
        str(repo), "thread-3", [str(tmp_path)], str(tmp_path / "managed")
    )
    assert binding.worktree_path is not None
    (binding.worktree_path / "README.md").write_text("keep this work\n", encoding="utf-8")

    with pytest.raises(DirtyWorktreeError, match="worktree has uncommitted changes"):
        await remove_thread_worktree(str(binding.worktree_path), str(binding.worktree_repo))

    assert (binding.worktree_path / "README.md").read_text(encoding="utf-8") == "keep this work\n"


async def test_non_git_workspace_falls_back_to_shared_folder(tmp_path: Path) -> None:
    source = tmp_path / "plain"
    source.mkdir()

    binding = await prepare_thread_workspace(
        str(source), "thread-4", [str(tmp_path)], str(tmp_path / "managed")
    )

    assert binding.mode == "shared"
    assert binding.workspace == source.resolve()
    assert "not a Git repository" in (binding.notice or "")


async def test_worktree_root_must_be_allowed_and_outside_repo(tmp_path: Path) -> None:
    repo = tmp_path / "source"
    _init_repo(repo)

    with pytest.raises(WorkspaceValidationError, match="inside one of ALLOWED"):
        await prepare_thread_workspace(
            str(repo), "thread-5", [str(repo)], str(tmp_path / "outside")
        )

    with pytest.raises(WorkspaceValidationError, match="outside the source Git"):
        await prepare_thread_workspace(
            str(repo), "thread-6", [str(tmp_path)], str(repo / ".worktrees")
        )
