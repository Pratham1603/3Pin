import logging
from pathlib import Path
from unittest.mock import AsyncMock, patch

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


def test_settings_data_dir_override_and_sqlite_path(tmp_path: Path) -> None:
    """Verify THREE_PIN_DATA_DIR overrides the default app data directory."""
    settings = Settings(_env_file=None, data_dir=str(tmp_path))
    assert settings.resolved_data_dir == tmp_path.resolve()
    assert settings.sqlite_path == tmp_path.resolve() / "3pin.sqlite3"


def test_settings_data_dir_comes_from_environment(
    tmp_path: Path, monkeypatch
) -> None:
    """Verify the THREE_PIN_DATA_DIR environment variable is honored."""
    monkeypatch.setenv("THREE_PIN_DATA_DIR", str(tmp_path / "local-data"))
    settings = Settings(_env_file=None)
    assert settings.resolved_data_dir == (tmp_path / "local-data").resolve()


def test_settings_default_data_dir_is_local_app_data() -> None:
    """Verify the default SQLite file lives under the local app data folder."""
    settings = Settings(_env_file=None)
    path = settings.sqlite_path
    assert path.name == "3pin.sqlite3"
    assert path.parent.name.lower() == "3pin"


def test_settings_parses_comma_separated_roots() -> None:
    """Verify comma-separated workspace roots are split properly."""
    settings = Settings(_env_file=None, allowed_workspace_roots="., code, work")
    assert settings.allowed_workspace_roots == [".", "code", "work"]


def test_broad_workspace_root_logs_clear_warning(caplog) -> None:
    """A project-wide root warns operators without changing its configured value."""
    settings = Settings(_env_file=None, allowed_workspace_roots=["."])
    with caplog.at_level(logging.WARNING):
        _warn_if_workspace_roots_include_project(settings)

    assert "ALLOWED_WORKSPACE_ROOTS includes broad or project-wide folder(s)" in caplog.text
    assert str(Path(__file__).resolve().parents[2]) in caplog.text
    assert settings.allowed_workspace_roots == ["."]


def test_parent_workspace_root_logs_broad_root_warning(caplog) -> None:
    """An allowed ancestor of the project is broad even when it is not the project itself."""
    project_parent = Path(__file__).resolve().parents[2].parent
    settings = Settings(_env_file=None, allowed_workspace_roots=[str(project_parent)])

    with caplog.at_level(logging.WARNING):
        _warn_if_workspace_roots_include_project(settings)

    assert "broad or project-wide folder(s)" in caplog.text
    assert str(project_parent) in caplog.text


def test_specific_workspace_root_does_not_warn(caplog, tmp_path: Path) -> None:
    """A separate sandbox folder does not trigger the broad-root warning."""
    settings = Settings(_env_file=None, allowed_workspace_roots=[str(tmp_path)])
    with caplog.at_level(logging.WARNING):
        _warn_if_workspace_roots_include_project(settings)

    assert "ALLOWED_WORKSPACE_ROOTS includes" not in caplog.text


def test_health_ok(tmp_path: Path) -> None:
    """Verify /health returns 200 ok when SQLite responds."""
    app = create_app(Settings(_env_file=None, data_dir=str(tmp_path)))
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "storage": "ok",
        "storage_backend": "sqlite",
    }


def test_health_degraded_when_storage_down(tmp_path: Path) -> None:
    """Verify /health returns 503 degraded when the SQLite ping fails."""
    app = create_app(Settings(_env_file=None, data_dir=str(tmp_path)))
    with (
        patch(
            "backend.app.db.sqlite.SQLiteDatabase.ping",
            new=AsyncMock(return_value=False),
        ),
        TestClient(app, base_url="http://127.0.0.1:8000") as client,
    ):
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "degraded",
        "storage": "error",
        "storage_backend": "sqlite",
    }
