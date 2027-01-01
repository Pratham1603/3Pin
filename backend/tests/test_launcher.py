import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from backend.app.config_store import AppConfig, save_config
from backend.launcher import (
    Launcher,
    LauncherError,
    build_child_env,
    build_parser,
    backend_command,
    find_free_port,
    is_port_available,
    is_port_open,
    main,
    resolve_backend_port,
    streamlit_command,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class _FakeProcess:
    """Minimal subprocess double recording calls and lifecycle actions."""

    def __init__(
        self,
        *,
        exit_after_poll: int | None = None,
        wait_timeout: bool = False,
        auto_stop: bool = True,
        stdout_text: str = "child output line\nsecond child line\nthird child line\n",
    ) -> None:
        self.returncode: int | None = None
        self.stdout = io.StringIO(stdout_text)
        self.exit_after_poll = exit_after_poll
        self.wait_timeout = wait_timeout
        self.auto_stop = auto_stop
        self.polls = 0
        self.command: list[str] = []
        self.kwargs: dict[str, Any] = {}
        self.signals: list[Any] = []
        self.terminated = False
        self.killed = False
        self.wait_timeouts: list[float | None] = []

    def poll(self) -> int | None:
        self.polls += 1
        if self.returncode is not None:
            return self.returncode
        if self.exit_after_poll is not None and self.polls >= self.exit_after_poll:
            self.returncode = 1
        return self.returncode

    def send_signal(self, sig: Any) -> None:
        self.signals.append(sig)
        if self.auto_stop:
            self.returncode = 0

    def terminate(self) -> None:
        self.terminated = True
        if self.auto_stop:
            self.returncode = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int | None:
        self.wait_timeouts.append(timeout)
        if self.returncode is not None:
            return self.returncode
        if self.wait_timeout:
            raise subprocess.TimeoutExpired("fake-process", timeout or 0)
        return None


class _Factory:
    def __init__(self, **process_kwargs: Any) -> None:
        self.process_kwargs = process_kwargs
        self.processes: list[_FakeProcess] = []

    def __call__(self, command: list[str], **kwargs: Any) -> _FakeProcess:
        process = _FakeProcess(**self.process_kwargs)
        process.command = list(command)
        process.kwargs = dict(kwargs)
        self.processes.append(process)
        return process


def test_find_free_port_and_resolve_backend_port_error_paths() -> None:
    """Free ports bind on loopback; busy or invalid explicit ports fail clearly."""
    port = find_free_port()
    assert 1 <= port <= 65535
    assert is_port_available("127.0.0.1", port)
    assert resolve_backend_port(0) != 0

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        busy_port = int(sock.getsockname()[1])
        assert not is_port_available("127.0.0.1", busy_port)
        with pytest.raises(LauncherError, match="already in use"):
            resolve_backend_port(busy_port)

    with pytest.raises(LauncherError, match="Invalid port"):
        resolve_backend_port(70000)


def test_child_commands_and_env_keep_token_out_of_command_line(tmp_path: Path) -> None:
    """Commands target loopback only and receive the token only through env."""
    backend = backend_command("python", 8123)
    streamlit = streamlit_command("python", 8124)
    assert backend == [
        "python",
        "-m",
        "uvicorn",
        "backend.app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        "8123",
    ]
    assert "127.0.0.1" in streamlit and "8124" in streamlit
    assert "streamlit" in streamlit

    token = "per-launch-secret-token"
    env = build_child_env(
        base_env={"PATH": "x", "WORKTREE_ROOT": "old"},
        data_dir=tmp_path,
        api_url="http://127.0.0.1:8123",
        api_token=token,
        allowed_workspace_roots=[str(tmp_path)],
        worktree_root=None,
    )
    assert env["API_TOKEN"] == token
    assert env["THREE_PIN_API_TOKEN"] == token
    assert env["THREE_PIN_API_URL"] == "http://127.0.0.1:8123"
    assert env["THREE_PIN_DATA_DIR"] == str(tmp_path)
    assert json.loads(env["ALLOWED_WORKSPACE_ROOTS"]) == [str(tmp_path)]
    assert "WORKTREE_ROOT" not in env
    assert "THREE_PIN_BOOTSTRAP_CODE" not in env
    assert token not in " ".join(backend + streamlit)

    bootstrap = "per-launch-bootstrap-code"
    env_with_bootstrap = build_child_env(
        base_env={"PATH": "x", "THREE_PIN_BOOTSTRAP_CODE": "stale"},
        data_dir=tmp_path,
        api_url="http://127.0.0.1:8123",
        api_token=token,
        allowed_workspace_roots=[str(tmp_path)],
        worktree_root=None,
        bootstrap_code=bootstrap,
    )
    assert env_with_bootstrap["THREE_PIN_BOOTSTRAP_CODE"] == bootstrap
    assert bootstrap not in " ".join(backend + streamlit)


def test_launcher_starts_supervises_logs_opens_browser_and_stops(
    tmp_path: Path,
) -> None:
    """Launcher passes config roots/env, opens UI URL, rotates logs, and cleans up."""
    data_dir = tmp_path / "local-data"
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    save_config(
        data_dir,
        AppConfig(allowed_workspace_roots=[str(sandbox.resolve())]),
    )
    factory = _Factory()
    opened: list[str] = []
    stop_event = threading.Event()
    frontend_dist = tmp_path / "frontend-dist"
    frontend_dist.mkdir()
    (frontend_dist / "index.html").write_text(
        "<!doctype html><div id=\"root\"></div>", encoding="utf-8"
    )

    def open_browser(url: str) -> bool:
        opened.append(url)
        stop_event.set()
        return True

    launcher = Launcher(
        data_dir=data_dir,
        process_factory=factory,
        browser_open=open_browser,
        health_check=lambda url: True,
        port_check=lambda host, port: True,
        base_env={"PATH": os.environ.get("PATH", "")},
        log_max_bytes=128,
        log_backup_count=1,
        frontend_dist=frontend_dist,
    )

    assert launcher.run(stop_event) == 0

    assert len(factory.processes) == 2
    backend_process, streamlit_process = factory.processes
    for process in factory.processes:
        assert process.kwargs["shell"] is False
        assert "API_TOKEN" not in " ".join(process.command)
        assert launcher.api_token not in " ".join(process.command)
        assert launcher.bootstrap_code not in " ".join(process.command)
        assert process.returncode is not None
    assert "uvicorn" in backend_process.command
    assert "streamlit" in streamlit_process.command
    assert launcher.backend_port_value != launcher.streamlit_port
    assert launcher.backend_port_value is not None
    assert launcher.streamlit_port is not None

    assert launcher.api_token is not None
    assert launcher.bootstrap_code is not None
    assert launcher.bootstrap_code != launcher.api_token
    assert launcher.ready_url == f"{launcher.backend_url}/app/"
    assert launcher.ui_url == (
        f"{launcher.backend_url}/app/#bootstrap={launcher.bootstrap_code}"
    )

    backend_env = backend_process.kwargs["env"]
    ui_env = streamlit_process.kwargs["env"]
    assert backend_env["API_TOKEN"] == launcher.api_token
    assert backend_env["THREE_PIN_BOOTSTRAP_CODE"] == launcher.bootstrap_code
    assert "THREE_PIN_BOOTSTRAP_CODE" not in ui_env
    assert ui_env["THREE_PIN_API_TOKEN"] == launcher.api_token
    assert backend_env["THREE_PIN_API_URL"] == launcher.backend_url
    assert ui_env["THREE_PIN_API_URL"] == launcher.backend_url
    assert ui_env["THREE_PIN_DATA_DIR"] == str(data_dir.resolve())
    assert json.loads(backend_env["ALLOWED_WORKSPACE_ROOTS"]) == [
        str(sandbox.resolve())
    ]
    assert opened == [launcher.ui_url]

    log_dir = data_dir / "logs"
    assert (log_dir / "launcher.log").exists()
    assert (log_dir / "backend.log").exists()
    assert (log_dir / "streamlit.log").exists()
    # Small rotating limit and backup count produce a rotated companion file.
    assert any(path.name.endswith(".log.1") for path in log_dir.iterdir())
    log_text = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in log_dir.iterdir()
    )
    assert "child output line" in log_text
    assert launcher.api_token not in log_text
    assert launcher.bootstrap_code not in log_text
    assert "#bootstrap=" not in log_text
    assert f"Ready: UI={launcher.ready_url}" in log_text


def test_launcher_falls_back_to_streamlit_when_frontend_not_built(
    tmp_path: Path,
) -> None:
    """Without frontend/dist, the launcher opens the legacy Streamlit URL."""
    data_dir = tmp_path / "fallback-data"
    factory = _Factory()
    opened: list[str] = []
    stop_event = threading.Event()

    def open_browser(url: str) -> bool:
        opened.append(url)
        stop_event.set()
        return True

    launcher = Launcher(
        data_dir=data_dir,
        process_factory=factory,
        browser_open=open_browser,
        health_check=lambda url: True,
        port_check=lambda host, port: True,
        base_env={},
        frontend_dist=tmp_path / "missing-frontend-dist",
    )

    assert launcher.run(stop_event) == 0
    assert launcher.streamlit_port is not None
    legacy_url = f"http://127.0.0.1:{launcher.streamlit_port}"
    assert launcher.ready_url == legacy_url
    assert launcher.ui_url == legacy_url
    assert opened == [legacy_url]
    assert launcher.bootstrap_code is not None
    assert launcher.bootstrap_code not in legacy_url
    backend_env = factory.processes[0].kwargs["env"]
    assert backend_env["THREE_PIN_BOOTSTRAP_CODE"] == launcher.bootstrap_code


def test_launcher_first_run_skips_browser_and_passes_empty_roots(
    tmp_path: Path,
) -> None:
    """Without config, launcher passes no default roots and --no-browser skips open."""
    factory = _Factory()
    stop_event = threading.Event()
    opened: list[str] = []

    def port_ready(host: str, port: int) -> bool:
        stop_event.set()
        return True

    launcher = Launcher(
        data_dir=tmp_path / "fresh-data",
        no_browser=True,
        process_factory=factory,
        browser_open=lambda url: opened.append(url) or True,
        health_check=lambda url: True,
        port_check=port_ready,
        base_env={},
    )

    assert launcher.run(stop_event) == 0
    assert opened == []
    backend_env = factory.processes[0].kwargs["env"]
    assert backend_env["ALLOWED_WORKSPACE_ROOTS"] == "[]"
    assert (tmp_path / "fresh-data" / "logs" / "launcher.log").exists()


def test_launcher_health_timeout_stops_started_children(tmp_path: Path) -> None:
    """A health timeout raises a launcher error and still shuts children down."""
    factory = _Factory()
    launcher = Launcher(
        data_dir=tmp_path / "timeout-data",
        process_factory=factory,
        no_browser=True,
        health_check=lambda url: False,
        health_timeout=0.0,
        base_env={},
    )
    with pytest.raises(LauncherError, match="did not become healthy"):
        launcher.run(threading.Event())
    assert len(factory.processes) == 2
    assert all(process.returncode is not None for process in factory.processes)


def test_launcher_detects_early_child_exit(tmp_path: Path) -> None:
    """An early backend exit produces a clear error naming the process."""
    factory = _Factory(exit_after_poll=1)
    launcher = Launcher(
        data_dir=tmp_path / "exit-data",
        process_factory=factory,
        no_browser=True,
        health_check=lambda url: False,
        base_env={},
    )
    with pytest.raises(LauncherError, match="backend exited unexpectedly with code 1"):
        launcher.run(threading.Event())
    assert all(process.returncode is not None for process in factory.processes)


def test_launcher_shutdown_falls_back_to_kill_after_timeout(tmp_path: Path) -> None:
    """Unresponsive children are killed after the graceful shutdown timeout."""
    factory = _Factory(wait_timeout=True, auto_stop=False)
    stop_event = threading.Event()
    launcher = Launcher(
        data_dir=tmp_path / "kill-data",
        process_factory=factory,
        browser_open=lambda url: stop_event.set() or True,
        health_check=lambda url: True,
        port_check=lambda host, port: True,
        base_env={},
        shutdown_timeout=0.01,
    )

    assert launcher.run(stop_event) == 0
    for process in factory.processes:
        assert process.killed is True
        assert process.returncode == -9
        assert 0.01 in process.wait_timeouts


def test_build_parser_defaults_and_main_returns_error_on_bad_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI supports --data-dir, --port, --no-browser and reports startup errors."""
    args = build_parser().parse_args(
        ["--data-dir", str(tmp_path), "--port", "9001", "--no-browser"]
    )
    assert args.data_dir == str(tmp_path)
    assert args.port == 9001
    assert args.no_browser is True

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        busy_port = int(sock.getsockname()[1])
        assert main(
            ["--data-dir", str(tmp_path), "--port", str(busy_port), "--no-browser"]
        ) == 1


def test_launcher_smoke_start_health_stop(tmp_path: Path) -> None:
    """Start a real launcher process, verify /health, and stop it gracefully."""
    data_dir = tmp_path / "smoke-data"
    backend_port = find_free_port()
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    popen_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "backend",
            "--no-browser",
            "--data-dir",
            str(data_dir),
            "--port",
            str(backend_port),
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        **popen_kwargs,
    )
    lines: list[str] = []
    lines_lock = threading.Lock()

    def drain() -> None:
        if process.stdout is None:
            return
        for line in process.stdout:
            with lines_lock:
                lines.append(line)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()

    def output() -> str:
        with lines_lock:
            return "".join(lines)

    try:
        deadline = time.monotonic() + 45.0
        health_payload: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise AssertionError(
                    f"launcher exited early with {process.returncode}: {output()}"
                )
            if "3PIN UI:" in output():
                try:
                    response = httpx.get(
                        f"http://127.0.0.1:{backend_port}/health",
                        timeout=1.0,
                        trust_env=False,
                    )
                    if response.status_code == 200:
                        health_payload = response.json()
                        break
                except httpx.HTTPError:
                    pass
            time.sleep(0.1)

        assert health_payload is not None, f"launcher did not become ready: {output()}"
        assert health_payload == {
            "status": "ok",
            "storage": "ok",
            "storage_backend": "sqlite",
        }
        assert "3PIN UI:" in output()
        assert "#bootstrap=" not in output()
        assert (data_dir / "3pin.sqlite3").exists()
        assert (data_dir / "logs" / "backend.log").exists()
        assert (data_dir / "logs" / "streamlit.log").exists()

        if os.name == "nt":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGINT)
        returncode = process.wait(timeout=20.0)
        reader.join(timeout=3.0)
        assert returncode == 0, f"launcher failed to stop cleanly: {output()}"
        stop_deadline = time.monotonic() + 5.0
        while time.monotonic() < stop_deadline and is_port_open(
            "127.0.0.1", backend_port
        ):
            time.sleep(0.1)
        assert not is_port_open("127.0.0.1", backend_port)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5.0)
        if process.stdout is not None:
            process.stdout.close()
        reader.join(timeout=1.0)
