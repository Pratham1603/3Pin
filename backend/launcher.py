"""One-command local 3PIN launcher for the backend and Streamlit UI."""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import logging.handlers
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable, TextIO

import httpx

from backend.app.config import Settings
from backend.app.config_store import ConfigError, load_config

HOST = "127.0.0.1"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
UI_APP_PATH = PROJECT_ROOT / "ui" / "app.py"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUP_COUNT = 3
HEALTH_TIMEOUT_SECONDS = 30.0
SHUTDOWN_TIMEOUT_SECONDS = 5.0
POLL_INTERVAL_SECONDS = 0.2
READY_POLL_INTERVAL_SECONDS = 0.25


class LauncherError(RuntimeError):
    """Raised when the launcher cannot start or maintain its child processes."""


def find_free_port(host: str = HOST, *, exclude: set[int] | None = None) -> int:
    """Ask the OS for a free loopback TCP port, optionally excluding some."""
    excluded = exclude or set()
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind((host, 0))
            port = int(sock.getsockname()[1])
        if port not in excluded:
            return port
    raise LauncherError(f"Could not find a free port on {host}.")


def is_port_available(host: str, port: int) -> bool:
    """Return True when a loopback port can be bound right now."""
    if not 1 <= port <= 65535:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def is_port_open(host: str, port: int) -> bool:
    """Return True when a TCP listener accepts a loopback connection."""
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def resolve_backend_port(requested: int) -> int:
    """Resolve an explicit backend port or choose a free one when requested is 0."""
    if requested == 0:
        return find_free_port(HOST)
    if not 1 <= requested <= 65535:
        raise LauncherError(f"Invalid port {requested}; use 1-65535 or 0 for automatic.")
    if not is_port_available(HOST, requested):
        raise LauncherError(f"Port {requested} on {HOST} is already in use.")
    return requested


def generate_api_token() -> str:
    """Create a random per-launch bearer token."""
    return secrets.token_urlsafe(32)


def backend_command(python_executable: str, port: int) -> list[str]:
    """Build the loopback-only uvicorn command without a shell."""
    return [
        python_executable,
        "-m",
        "uvicorn",
        "backend.app.main:app",
        "--host",
        HOST,
        "--port",
        str(port),
    ]


def streamlit_command(python_executable: str, port: int) -> list[str]:
    """Build the loopback-only Streamlit command without a shell."""
    return [
        python_executable,
        "-m",
        "streamlit",
        "run",
        str(UI_APP_PATH),
        "--server.address",
        HOST,
        "--server.port",
        str(port),
        "--server.headless",
        "true",
        "--browser.gatherUsageStats",
        "false",
    ]


def build_child_env(
    *,
    base_env: Mapping[str, str] | None,
    data_dir: Path,
    api_url: str,
    api_token: str,
    allowed_workspace_roots: list[str],
    worktree_root: str | None,
    bootstrap_code: str | None = None,
) -> dict[str, str]:
    """Build child environment with the per-launch token and local paths."""
    env = dict(os.environ if base_env is None else base_env)
    env["THREE_PIN_DATA_DIR"] = str(data_dir)
    env["THREE_PIN_API_URL"] = api_url
    env["THREE_PIN_API_TOKEN"] = api_token
    env["API_TOKEN"] = api_token
    if bootstrap_code:
        env["THREE_PIN_BOOTSTRAP_CODE"] = bootstrap_code
    else:
        env.pop("THREE_PIN_BOOTSTRAP_CODE", None)
    env["ALLOWED_WORKSPACE_ROOTS"] = json.dumps(allowed_workspace_roots)
    if worktree_root:
        env["WORKTREE_ROOT"] = worktree_root
    else:
        env.pop("WORKTREE_ROOT", None)
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        str(PROJECT_ROOT)
        if not existing_pythonpath
        else str(PROJECT_ROOT) + os.pathsep + existing_pythonpath
    )
    env["PYTHONUNBUFFERED"] = "1"
    return env


def check_health(api_url: str) -> bool:
    """Return True when the local backend /health endpoint reports ok."""
    try:
        with httpx.Client(trust_env=False, timeout=1.0) as client:
            response = client.get(f"{api_url}/health")
        return (
            response.status_code == 200
            and response.json().get("status") == "ok"
        )
    except (httpx.HTTPError, ValueError):
        return False


def _pump_stream(stream: TextIO | None, logger: logging.Logger) -> None:
    if stream is None:
        return
    try:
        for line in stream:
            text = line.rstrip("\r\n")
            if text:
                logger.info("%s", text)
    except (OSError, ValueError):
        pass
    finally:
        with contextlib.suppress(OSError, ValueError):
            stream.close()


class Launcher:
    """Start, supervise, and cleanly stop the local backend and UI processes."""

    def __init__(
        self,
        *,
        data_dir: Path | str,
        backend_port: int = 0,
        no_browser: bool = False,
        python_executable: str | None = None,
        base_env: Mapping[str, str] | None = None,
        process_factory: Callable[..., Any] = subprocess.Popen,
        browser_open: Callable[[str], Any] = webbrowser.open,
        health_check: Callable[[str], bool] = check_health,
        port_check: Callable[[str, int], bool] = is_port_open,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        log_max_bytes: int = LOG_MAX_BYTES,
        log_backup_count: int = LOG_BACKUP_COUNT,
        health_timeout: float = HEALTH_TIMEOUT_SECONDS,
        shutdown_timeout: float = SHUTDOWN_TIMEOUT_SECONDS,
        poll_interval: float = POLL_INTERVAL_SECONDS,
        ready_poll_interval: float = READY_POLL_INTERVAL_SECONDS,
        frontend_dist: Path | str | None = None,
    ) -> None:
        self.data_dir = Path(data_dir).expanduser()
        self.backend_port = backend_port
        self.no_browser = no_browser
        self.python_executable = python_executable or sys.executable
        self.frontend_dist = (
            Path(frontend_dist)
            if frontend_dist is not None
            else PROJECT_ROOT / "frontend" / "dist"
        )
        self.base_env = base_env
        self.process_factory = process_factory
        self.browser_open = browser_open
        self.health_check = health_check
        self.port_check = port_check
        self.sleep = sleep
        self.clock = clock
        self.log_max_bytes = log_max_bytes
        self.log_backup_count = log_backup_count
        self.health_timeout = health_timeout
        self.shutdown_timeout = shutdown_timeout
        self.poll_interval = poll_interval
        self.ready_poll_interval = ready_poll_interval

        self.backend_url: str | None = None
        self.ui_url: str | None = None
        self.ready_url: str | None = None
        self.api_token: str | None = None
        self.bootstrap_code: str | None = None
        self.backend_port_value: int | None = None
        self.streamlit_port: int | None = None
        self._processes: list[Any] = []
        self._process_names: list[str] = []
        self._log_threads: list[threading.Thread] = []
        self._log_handlers: list[logging.Handler] = []
        self._loggers: dict[str, logging.Logger] = {}

    def _create_rotating_logger(self, name: str, filename: str) -> logging.Logger:
        logger = logging.getLogger(f"3pin.launcher.{name}")
        logger.setLevel(logging.INFO)
        logger.propagate = False
        for existing in list(logger.handlers):
            logger.removeHandler(existing)
            with contextlib.suppress(OSError):
                existing.close()
        handler = logging.handlers.RotatingFileHandler(
            self.data_dir / "logs" / filename,
            maxBytes=self.log_max_bytes,
            backupCount=self.log_backup_count,
            encoding="utf-8",
            delay=False,
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        )
        logger.addHandler(handler)
        self._log_handlers.append(handler)
        return logger

    def _spawn(self, command: list[str], env: dict[str, str]) -> Any:
        kwargs: dict[str, Any] = {
            "cwd": str(PROJECT_ROOT),
            "env": env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
            "shell": False,
        }
        if os.name == "nt":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            kwargs["start_new_session"] = True
        return self.process_factory(command, **kwargs)

    def _start_logging_pump(
        self, process: Any, logger: logging.Logger, label: str
    ) -> None:
        thread = threading.Thread(
            target=_pump_stream,
            args=(getattr(process, "stdout", None), logger),
            name=f"3pin-{label}-log",
            daemon=True,
        )
        thread.start()
        self._log_threads.append(thread)

    def _check_children_alive(self) -> None:
        for name, process in zip(self._process_names, self._processes):
            code = process.poll()
            if code is not None:
                raise LauncherError(
                    f"{name} exited unexpectedly with code {code}. "
                    f"See logs in {self.data_dir / 'logs'}."
                )

    def _wait_for_health(
        self, stop_event: threading.Event, launcher_log: logging.Logger
    ) -> bool:
        assert self.backend_url is not None
        deadline = self.clock() + self.health_timeout
        while True:
            if stop_event.is_set():
                return False
            if self.health_check(self.backend_url):
                launcher_log.info("Backend health check passed: %s", self.backend_url)
                return True
            self._check_children_alive()
            if self.clock() >= deadline:
                raise LauncherError(
                    f"Backend did not become healthy within {self.health_timeout:g}s. "
                    f"See logs in {self.data_dir / 'logs'}."
                )
            self.sleep(self.ready_poll_interval)

    def _wait_for_streamlit(
        self, stop_event: threading.Event, launcher_log: logging.Logger
    ) -> bool:
        assert self.streamlit_port is not None
        deadline = self.clock() + self.health_timeout
        while True:
            if stop_event.is_set():
                return False
            if self.port_check(HOST, self.streamlit_port):
                launcher_log.info("Streamlit is listening on port %s", self.streamlit_port)
                return True
            self._check_children_alive()
            if self.clock() >= deadline:
                raise LauncherError(
                    f"Streamlit did not start within {self.health_timeout:g}s. "
                    f"See logs in {self.data_dir / 'logs'}."
                )
            self.sleep(self.ready_poll_interval)

    def _request_graceful_stop(self, process: Any) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
            try:
                process.send_signal(signal.CTRL_BREAK_EVENT)
                return
            except (OSError, ValueError, AttributeError):
                pass
        try:
            process.terminate()
        except (OSError, ValueError, AttributeError):
            pass

    def _shutdown_processes(self) -> None:
        processes = list(reversed(self._processes))
        for process in processes:
            try:
                self._request_graceful_stop(process)
            except (OSError, ValueError):
                pass
        for process in processes:
            try:
                if process.poll() is not None:
                    continue
                process.wait(timeout=self.shutdown_timeout)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError, ValueError, AttributeError):
                    process.kill()
                with contextlib.suppress(
                    subprocess.TimeoutExpired, OSError, ValueError, AttributeError
                ):
                    process.wait(timeout=1.0)
            except (OSError, ValueError, AttributeError):
                pass
        self._processes = []
        self._process_names = []

    def _join_log_threads(self) -> None:
        for thread in self._log_threads:
            thread.join(timeout=2.0)
        self._log_threads = []

    def _close_logging(self) -> None:
        for logger in self._loggers.values():
            for handler in list(logger.handlers):
                logger.removeHandler(handler)
                with contextlib.suppress(OSError):
                    handler.close()
        self._log_handlers = []
        self._loggers = {}

    def run(self, stop_event: threading.Event | None = None) -> int:
        """Start both child processes, wait for health, and block until stopped."""
        stop = stop_event or threading.Event()
        self.data_dir = self.data_dir.resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "logs").mkdir(parents=True, exist_ok=True)

        try:
            stored_config = load_config(self.data_dir)
        except ConfigError as exc:
            raise LauncherError(str(exc)) from exc
        allowed_roots = (
            list(stored_config.allowed_workspace_roots) if stored_config else []
        )
        worktree_root = stored_config.worktree_root if stored_config else None

        self.backend_port_value = resolve_backend_port(self.backend_port)
        self.streamlit_port = find_free_port(HOST, exclude={self.backend_port_value})
        self.api_token = generate_api_token()
        self.bootstrap_code = generate_api_token()
        self.backend_url = f"http://{HOST}:{self.backend_port_value}"
        legacy_ui_url = f"http://{HOST}:{self.streamlit_port}"
        frontend_built = (self.frontend_dist / "index.html").is_file()
        if frontend_built:
            self.ready_url = f"{self.backend_url}/app/"
            self.ui_url = (
                f"{self.backend_url}/app/#bootstrap={self.bootstrap_code}"
            )
        else:
            self.ready_url = legacy_ui_url
            self.ui_url = legacy_ui_url

        child_env = build_child_env(
            base_env=self.base_env,
            data_dir=self.data_dir,
            api_url=self.backend_url,
            api_token=self.api_token,
            allowed_workspace_roots=allowed_roots,
            worktree_root=worktree_root,
            bootstrap_code=self.bootstrap_code,
        )
        # Only the backend needs the one-time bootstrap code.
        streamlit_env = dict(child_env)
        streamlit_env.pop("THREE_PIN_BOOTSTRAP_CODE", None)

        launcher_log = self._create_rotating_logger("launcher", "launcher.log")
        backend_log = self._create_rotating_logger("backend", "backend.log")
        streamlit_log = self._create_rotating_logger("streamlit", "streamlit.log")
        self._loggers = {
            "launcher": launcher_log,
            "backend": backend_log,
            "streamlit": streamlit_log,
        }
        launcher_log.info(
            "Starting 3PIN (data_dir=%s, backend_port=%s, ui_port=%s, roots=%s)",
            self.data_dir,
            self.backend_port_value,
            self.streamlit_port,
            len(allowed_roots),
        )

        try:
            commands = [
                (
                    "backend",
                    backend_command(self.python_executable, self.backend_port_value),
                    backend_log,
                    child_env,
                ),
                (
                    "streamlit",
                    streamlit_command(self.python_executable, self.streamlit_port),
                    streamlit_log,
                    streamlit_env,
                ),
            ]
            for name, command, logger, env in commands:
                process = self._spawn(command, env)
                self._processes.append(process)
                self._process_names.append(name)
                self._start_logging_pump(process, logger, name)

            if not self._wait_for_health(stop, launcher_log):
                return 0
            if not self._wait_for_streamlit(stop, launcher_log):
                return 0
            if not self.no_browser and self.ui_url is not None:
                self.browser_open(self.ui_url)
            launcher_log.info("Ready: UI=%s API=%s", self.ready_url, self.backend_url)
            print(f"3PIN UI:  {self.ready_url}", flush=True)
            print(f"3PIN API: {self.backend_url}", flush=True)

            while not stop.wait(self.poll_interval):
                self._check_children_alive()
            return 0
        finally:
            self._shutdown_processes()
            self._join_log_threads()
            self._close_logging()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="3pin",
        description="Start the local 3PIN backend and Streamlit UI on loopback ports.",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Data directory for SQLite, config, and rotating logs.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Backend port on 127.0.0.1 (default 0 chooses a free port).",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open the UI in the default browser.",
    )
    return parser


def _install_signal_handlers(stop_event: threading.Event) -> Callable[[], None]:
    previous: dict[int, Any] = {}

    def handle_signal(signum: int, frame: Any) -> None:
        stop_event.set()

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, handle_signal)
        except (OSError, ValueError):
            pass

    def restore() -> None:
        for sig, old_handler in previous.items():
            with contextlib.suppress(OSError, ValueError):
                signal.signal(sig, old_handler)

    return restore


def main(argv: list[str] | None = None) -> int:
    """Console-script / `python -m backend` entry point."""
    args = build_parser().parse_args(argv)
    try:
        data_dir = (
            Path(args.data_dir).expanduser()
            if args.data_dir
            else Settings().resolved_data_dir
        )
    except Exception as exc:
        print(f"3PIN launcher error: {exc}", file=sys.stderr)
        return 1

    stop_event = threading.Event()
    restore_handlers = _install_signal_handlers(stop_event)
    launcher = Launcher(
        data_dir=data_dir,
        backend_port=args.port,
        no_browser=args.no_browser,
    )
    try:
        return launcher.run(stop_event)
    except (LauncherError, ConfigError) as exc:
        print(f"3PIN launcher error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        restore_handlers()
