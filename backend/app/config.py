import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def _normalize_loopback_origin(value: str) -> str:
    """Validate and normalize an exact http(s) loopback origin with no path."""
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Origin must be an http(s) loopback origin: {value}")
    if parsed.username or parsed.password or parsed.path not in {"", "/"}:
        raise ValueError(f"Origin must not include credentials or a path: {value}")
    if parsed.query or parsed.fragment:
        raise ValueError(f"Origin must not include a query or fragment: {value}")
    if parsed.hostname.lower() not in LOOPBACK_HOSTNAMES:
        raise ValueError(f"Origin host must be loopback: {value}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid origin port: {value}") from exc
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default_port = 80 if parsed.scheme == "http" else 443
    if port is not None and port != default_port:
        host = f"{host}:{port}"
    return f"{parsed.scheme}://{host}"


class Settings(BaseSettings):
    """Application settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        populate_by_name=True,
        extra="ignore",
    )

    app_name: str = "3PIN"
    host: str = "127.0.0.1"
    port: int = 8000
    data_dir: str | None = Field(default=None, alias="THREE_PIN_DATA_DIR")
    allowed_workspace_roots: Annotated[list[str], NoDecode] = ["."]
    worktree_root: str | None = None
    api_token: SecretStr | None = None
    bootstrap_code: SecretStr | None = Field(
        default=None, alias="THREE_PIN_BOOTSTRAP_CODE"
    )
    dev_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=list, alias="THREE_PIN_DEV_ORIGINS"
    )
    frontend_dist_dir: str | None = Field(
        default=None, alias="THREE_PIN_FRONTEND_DIST"
    )
    sse_heartbeat_seconds: float = Field(
        default=15.0, gt=0, alias="THREE_PIN_SSE_HEARTBEAT_SECONDS"
    )

    @property
    def resolved_data_dir(self) -> Path:
        """Return the local application data directory for SQLite storage."""
        if self.data_dir:
            return Path(os.path.expandvars(self.data_dir)).expanduser().resolve()
        if os.name == "nt":
            appdata = os.environ.get("APPDATA")
            base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
            return (base / "3PIN").resolve()
        xdg_data_home = os.environ.get("XDG_DATA_HOME")
        base = Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share"
        return (base / "3pin").resolve()

    @property
    def sqlite_path(self) -> Path:
        """Return the SQLite database file path."""
        return self.resolved_data_dir / "3pin.sqlite3"

    @property
    def resolved_frontend_dist(self) -> Path:
        """Return the built frontend directory used for SPA serving."""
        if self.frontend_dist_dir:
            return (
                Path(os.path.expandvars(self.frontend_dist_dir.strip()))
                .expanduser()
                .resolve()
            )
        return (Path(__file__).resolve().parents[2] / "frontend" / "dist").resolve()

    @field_validator("api_token", "bootstrap_code", mode="before")
    @classmethod
    def parse_empty_secret(cls, value: object) -> object:
        """Treat blank secret values as disabled (None)."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("dev_origins", mode="before")
    @classmethod
    def parse_dev_origins(cls, value: object) -> list[str]:
        """Parse comma-separated or JSON-encoded strict loopback dev origins."""
        if isinstance(value, list):
            items = [str(item).strip() for item in value if str(item).strip()]
        elif isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                items = []
            elif stripped.startswith("["):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("THREE_PIN_DEV_ORIGINS must be a JSON list")
                items = [str(item).strip() for item in parsed if str(item).strip()]
            else:
                items = [part.strip() for part in stripped.split(",") if part.strip()]
        else:
            raise ValueError("dev_origins must be a list or string")

        normalized: list[str] = []
        for item in items:
            origin = _normalize_loopback_origin(item)
            if origin not in normalized:
                normalized.append(origin)
        return normalized

    @field_validator("allowed_workspace_roots", mode="before")
    @classmethod
    def parse_allowed_workspace_roots(cls, value: object) -> list[str]:
        """Parse comma-separated or JSON-encoded workspace root paths."""
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return ["."]
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [part.strip() for part in stripped.split(",") if part.strip()]
        raise ValueError("allowed_workspace_roots must be a list or string")


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
