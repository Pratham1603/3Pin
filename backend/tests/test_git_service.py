import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.app.services import (
    GitUnavailableError,
    WorkspaceValidationError,
    get_git_diff,
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")


async def test_git_diff_modified_and_untracked_files(tmp_path: Path) -> None:
    """Verify tracked diffs and untracked files are returned for a git repo."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    tracked = repo / "app.py"
    tracked.write_text("print('v1')\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "init")

    tracked.write_text("print('v2')\n", encoding="utf-8")
    (repo / "notes.txt").write_text("untracked\n", encoding="utf-8")

    result = await get_git_diff(str(repo), [str(tmp_path)])
    assert result.is_git_repo is True
    assert result.truncated is False
    assert "-print('v1')" in result.diff
    assert "+print('v2')" in result.diff
    assert result.untracked_files == ["notes.txt"]
    assert result.untracked_previews == {"notes.txt": "untracked\n"}
    assert result.untracked_skipped == {}


async def test_git_diff_skips_binary_and_oversized_untracked_files(tmp_path: Path) -> None:
    """Untracked previews are text-only and bounded per file."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "notes.txt").write_text("hello", encoding="utf-8")
    (repo / "image.bin").write_bytes(b"\x00\x01")
    (repo / "large.txt").write_text("long enough", encoding="utf-8")

    result = await get_git_diff(
        str(repo), [str(tmp_path)], max_untracked_file_bytes=8
    )

    assert result.untracked_previews == {"notes.txt": "hello"}
    assert result.untracked_skipped == {
        "image.bin": "Binary files are not previewed.",
        "large.txt": "File exceeds the 8-byte preview limit.",
    }


async def test_git_diff_repo_without_commits_yet(tmp_path: Path) -> None:
    """Verify working diff works when HEAD does not exist yet."""
    repo = tmp_path / "fresh"
    _init_repo(repo)
    tracked = repo / "main.py"
    tracked.write_text("a = 1\n", encoding="utf-8")
    _git(repo, "add", "main.py")
    tracked.write_text("a = 2\n", encoding="utf-8")
    (repo / "extra.txt").write_text("hello\n", encoding="utf-8")

    result = await get_git_diff(str(repo), [str(tmp_path)])
    assert result.is_git_repo is True
    assert "+a = 2" in result.diff
    assert result.untracked_files == ["extra.txt"]


async def test_git_diff_handles_binary_files(tmp_path: Path) -> None:
    """Verify binary file diffs do not crash UTF-8 decoding."""
    repo = tmp_path / "binrepo"
    _init_repo(repo)
    bin_file = repo / "data.bin"
    bin_file.write_bytes(b"\x00\x01\x02\x03")
    _git(repo, "add", "data.bin")
    _git(repo, "commit", "-m", "add binary")

    bin_file.write_bytes(b"\x00\xff\xfe\xfd")
    result = await get_git_diff(str(repo), [str(tmp_path)])
    assert result.is_git_repo is True
    assert "data.bin" in result.diff


async def test_git_diff_not_a_git_repo(tmp_path: Path) -> None:
    """Verify non-git directory returns is_git_repo=False cleanly."""
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    (plain_dir / "file.txt").write_text("hi", encoding="utf-8")

    result = await get_git_diff(str(plain_dir), [str(tmp_path)])
    assert result.is_git_repo is False
    assert result.diff == ""
    assert result.untracked_files == []
    assert result.truncated is False


async def test_git_diff_truncation(tmp_path: Path) -> None:
    """Verify very large diffs are capped and set truncated=True."""
    repo = tmp_path / "large"
    _init_repo(repo)
    big = repo / "big.txt"
    big.write_text("line\n", encoding="utf-8")
    _git(repo, "add", "big.txt")
    _git(repo, "commit", "-m", "init")

    big.write_text("x" * 5000 + "\n", encoding="utf-8")
    result = await get_git_diff(str(repo), [str(tmp_path)], max_bytes=200)
    assert result.is_git_repo is True
    assert result.truncated is True
    assert len(result.diff.encode("utf-8")) <= 200


async def test_git_diff_rejects_outside_allowed_roots(tmp_path: Path) -> None:
    """Verify workspace validation rejects folders outside allowed_roots."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(WorkspaceValidationError):
        await get_git_diff(str(outside), [str(allowed)])


async def test_git_diff_missing_git_binary(tmp_path: Path) -> None:
    """Verify missing git executable raises GitUnavailableError."""
    with patch("backend.app.services.git_service.shutil.which", return_value=None):
        with pytest.raises(GitUnavailableError):
            await get_git_diff(str(tmp_path), [str(tmp_path)])
