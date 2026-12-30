import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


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

    @field_validator("api_token", mode="before")
    @classmethod
    def parse_empty_api_token(cls, value: object) -> object:
        """Treat blank API_TOKEN values as disabled (None)."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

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
