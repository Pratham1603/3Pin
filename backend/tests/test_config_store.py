import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app.agents import AgentRegistry, FakeAdapter
from backend.app.config import Settings
from backend.app.config_store import (
    AppConfig,
    ConfigError,
    broad_root_warnings,
    config_path,
    load_config,
    normalize_workspace_roots,
    save_config,
)
from backend.app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _make_app(tmp_path: Path, *, roots: list[str] | None = None, api_token: str | None = None):
    registry = AgentRegistry()
    registry.register(FakeAdapter)
    settings = Settings(
        _env_file=None,
        data_dir=str(tmp_path / "data"),
        allowed_workspace_roots=[] if roots is None else roots,
        api_token=api_token,
    )
    return create_app(settings, registry=registry)


def test_normalize_workspace_roots_validates_and_deduplicates(tmp_path: Path) -> None:
    """Selected folders must exist, be directories, and be stored resolved."""
    folder = tmp_path / "sandbox"
    folder.mkdir()
    file_path = tmp_path / "not-a-folder.txt"
    file_path.write_text("x", encoding="utf-8")

    roots = normalize_workspace_roots(
        [f" {folder} ", str(folder), ""]
    )
    assert roots == [str(folder.resolve())]

    with pytest.raises(ConfigError, match="At least one"):
        normalize_workspace_roots(["  ", ""])
    with pytest.raises(ConfigError, match="does not exist"):
        normalize_workspace_roots([str(tmp_path / "missing")])
    with pytest.raises(ConfigError, match="not a directory"):
        normalize_workspace_roots([str(file_path)])


def test_broad_root_warnings_cover_root_home_project_and_dot(tmp_path: Path) -> None:
    """Broad folder choices warn; a narrow sandbox folder does not."""
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    assert broad_root_warnings([str(sandbox)]) == []
    for broad in (".", str(PROJECT_ROOT), str(Path.home()), str(PROJECT_ROOT.parent)):
        warnings = broad_root_warnings([broad])
        assert warnings, f"expected broad warning for {broad}"
        assert "broad folder" in warnings[0]


def test_save_and_load_config_stays_in_data_dir(tmp_path: Path) -> None:
    """Config is saved atomically inside the data directory only."""
    data_dir = tmp_path / "local-data"
    config = AppConfig(
        allowed_workspace_roots=[str(tmp_path / "sandbox")],
        worktree_root=None,
    )

    path = save_config(data_dir, config)

    assert path == config_path(data_dir)
    assert path.parent == data_dir.resolve()
    assert path.exists()
    assert json.loads(path.read_text(encoding="utf-8"))["allowed_workspace_roots"] == [
        str(tmp_path / "sandbox")
    ]
    assert load_config(data_dir) == config
    assert load_config(tmp_path / "empty-data") is None
    assert not any(p.name.endswith(".tmp") for p in data_dir.iterdir())


def test_load_config_rejects_invalid_json(tmp_path: Path) -> None:
    """A corrupt config file produces a clear ConfigError."""
    data_dir = tmp_path / "bad-data"
    save_config(data_dir, AppConfig())
    config_path(data_dir).write_text("{broken", encoding="utf-8")
    with pytest.raises(ConfigError, match="Could not read config file"):
        load_config(data_dir)


def test_config_api_first_run_save_and_workspace_use(tmp_path: Path) -> None:
    """GET reports unconfigured; PUT validates and persists roots for new threads."""
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    app = _make_app(tmp_path)
    data_dir = tmp_path / "data"

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        initial = client.get("/config")
        assert initial.status_code == 200
        assert initial.json() == {
            "configured": False,
            "allowed_workspace_roots": [],
            "worktree_root": None,
            "broad_root_warnings": [],
        }

        missing = client.put(
            "/config", json={"allowed_workspace_roots": [str(tmp_path / "missing")]}
        )
        assert missing.status_code == 422
        assert "does not exist" in missing.json()["detail"]

        created = client.put(
            "/config", json={"allowed_workspace_roots": [str(sandbox)]}
        )
        assert created.status_code == 200
        payload = created.json()
        assert payload["configured"] is True
        assert payload["allowed_workspace_roots"] == [str(sandbox.resolve())]
        assert payload["broad_root_warnings"] == []
        assert (data_dir / "config.json").exists()
        assert json.loads((data_dir / "config.json").read_text(encoding="utf-8"))[
            "allowed_workspace_roots"
        ] == [str(sandbox.resolve())]
        assert app.state.settings.allowed_workspace_roots == [str(sandbox.resolve())]

        thread = client.post(
            "/threads",
            json={"agent": "fake", "workspace": str(sandbox)},
        )
        assert thread.status_code == 201


def test_config_api_warns_before_saving_broad_folders(tmp_path: Path) -> None:
    """Broad folders require explicit confirmation and warn in the response."""
    app = _make_app(tmp_path)
    data_dir = tmp_path / "data"

    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        warned = client.put(
            "/config", json={"allowed_workspace_roots": [str(PROJECT_ROOT)]}
        )
        assert warned.status_code == 409
        assert "broad" in warned.json()["detail"].lower()
        assert not (data_dir / "config.json").exists()

        confirmed = client.put(
            "/config",
            json={
                "allowed_workspace_roots": [str(PROJECT_ROOT)],
                "confirm_broad_roots": True,
            },
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["configured"] is True
        assert confirmed.json()["broad_root_warnings"]
        assert (data_dir / "config.json").exists()


def test_config_api_is_protected_by_api_token(tmp_path: Path) -> None:
    """/config follows the same optional bearer-token protection as other APIs."""
    app = _make_app(tmp_path, api_token="secret-token")
    with TestClient(app, base_url="http://127.0.0.1:8000") as client:
        assert client.get("/config").status_code == 401
        authorized = client.get(
            "/config", headers={"Authorization": "Bearer secret-token"}
        )
        assert authorized.status_code == 200
