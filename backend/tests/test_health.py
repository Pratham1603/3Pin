from unittest.mock import AsyncMock, patch
import logging
from pathlib import Path

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import _warn_if_workspace_roots_include_project, create_app


def test_settings_defaults() -> None:
    """Verify default settings bind safely to localhost."""
    settings = Settings(_env_file=None)
    assert settings.app_name == "3PIN"
    assert settings.host == "127.0.0.1"
    assert settings.port == 8000
    assert settings.allowed_workspace_roots == ["."]
    assert settings.worktree_root is None


def test_settings_parses_comma_separated_roots() -> None:
    """Verify comma-separated workspace roots are split properly."""
    settings = Settings(_env_file=None, allowed_workspace_roots="., C:/code, /tmp/work")
    assert settings.allowed_workspace_roots == [".", "C:/code", "/tmp/work"]


def test_broad_workspace_root_logs_clear_warning(caplog) -> None:
    """A project-wide root warns operators without changing its configured value."""
    settings = Settings(_env_file=None, allowed_workspace_roots=["."])
    with caplog.at_level(logging.WARNING):
        _warn_if_workspace_roots_include_project(settings)

    assert "ALLOWED_WORKSPACE_ROOTS includes the 3PIN project folder" in caplog.text
    assert str(Path(__file__).resolve().parents[2]) in caplog.text
    assert settings.allowed_workspace_roots == ["."]


def test_specific_workspace_root_does_not_warn(caplog, tmp_path: Path) -> None:
    """A separate sandbox folder does not trigger the broad-root warning."""
    settings = Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path)])
    with caplog.at_level(logging.WARNING):
        _warn_if_workspace_roots_include_project(settings)

    assert "ALLOWED_WORKSPACE_ROOTS includes" not in caplog.text


def test_health_ok() -> None:
    """Verify /health returns 200 ok when MongoDB and Redis respond."""
    app = create_app(Settings(_env_file=None))
    with (
        patch("backend.app.api.health.ping_mongo", new=AsyncMock(return_value=True)),
        patch("backend.app.api.health.ping_redis", new=AsyncMock(return_value=True)),
        TestClient(app) as client,
    ):
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "mongo": "ok", "redis": "ok"}


def test_health_degraded_when_dependency_down() -> None:
    """Verify /health returns 503 degraded when a dependency ping fails."""
    app = create_app(Settings(_env_file=None))
    with (
        patch("backend.app.api.health.ping_mongo", new=AsyncMock(return_value=False)),
        patch("backend.app.api.health.ping_redis", new=AsyncMock(return_value=True)),
        TestClient(app) as client,
    ):
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "mongo": "error", "redis": "ok"}
