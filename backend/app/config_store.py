"""Local launcher configuration stored inside the 3PIN data directory."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

CONFIG_FILENAME = "config.json"
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ConfigError(ValueError):
    """Raised when local configuration is missing, unreadable, or invalid."""


class AppConfig(BaseModel):
    """Non-secret local configuration persisted as JSON in the data directory."""

    version: int = 1
    allowed_workspace_roots: list[str] = Field(default_factory=list)
    worktree_root: str | None = None


def config_path(data_dir: Path | str) -> Path:
    """Return the config file path inside the resolved data directory."""
    return Path(data_dir).expanduser().resolve() / CONFIG_FILENAME


def normalize_workspace_roots(raw_roots: list[str]) -> list[str]:
    """Validate, resolve, and de-duplicate user-selected workspace folders."""
    roots: list[str] = []
    seen: set[str] = set()
    for raw in raw_roots:
        text = str(raw).strip()
        if not text:
            continue
        candidate = Path(os.path.expandvars(text)).expanduser()
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            raise ConfigError(f"Could not resolve folder '{text}': {exc}") from exc
        if not resolved.exists() or not resolved.is_dir():
            raise ConfigError(
                f"Allowed folder does not exist or is not a directory: {text}"
            )
        key = os.path.normcase(str(resolved))
        if key not in seen:
            seen.add(key)
            roots.append(str(resolved))
    if not roots:
        raise ConfigError("At least one allowed folder is required.")
    return roots


def find_broad_workspace_roots(raw_roots: list[str]) -> list[Path]:
    """Return configured roots that are broad (root, home, project, or ancestor)."""
    home_root = Path.home().resolve()
    broad_roots: list[Path] = []
    seen: set[str] = set()
    for root in raw_roots:
        text = str(root).strip()
        if not text:
            continue
        resolved = Path(os.path.expandvars(text)).expanduser().resolve()
        if (
            text == "."
            or resolved == Path(resolved.anchor)
            or resolved == home_root
            or home_root.is_relative_to(resolved)
            or _PROJECT_ROOT.is_relative_to(resolved)
        ):
            key = os.path.normcase(str(resolved))
            if key not in seen:
                seen.add(key)
                broad_roots.append(resolved)
    return broad_roots


def broad_root_warnings(raw_roots: list[str]) -> list[str]:
    """Return human-readable warnings for broad workspace root selections."""
    return [
        f"'{resolved}' is a broad folder. Choose a specific project or sandbox folder."
        for resolved in find_broad_workspace_roots(raw_roots)
    ]


def load_config(data_dir: Path | str) -> AppConfig | None:
    """Load data-directory config, returning None when first-run setup is needed."""
    path = config_path(data_dir)
    if not path.exists():
        return None
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from exc
    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(f"Invalid config file {path}: {exc}") from exc


def save_config(data_dir: Path | str, config: AppConfig) -> Path:
    """Atomically write local configuration inside the data directory."""
    directory = Path(data_dir).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / CONFIG_FILENAME
    temporary_name: str | None = None
    try:
        fd, temporary_name = tempfile.mkstemp(
            dir=directory, prefix=".config-", suffix=".tmp"
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(config.model_dump(), handle, indent=2)
            handle.write("\n")
        os.replace(temporary_name, path)
        temporary_name = None
    except OSError as exc:
        raise ConfigError(f"Could not save config file {path}: {exc}") from exc
    finally:
        if temporary_name is not None:
            with contextlib.suppress(OSError):
                os.unlink(temporary_name)
    return path
