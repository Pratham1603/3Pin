import json
from functools import lru_cache
from typing import Annotated

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "3PIN"
    host: str = "127.0.0.1"
    port: int = 8000
    mongo_uri: str = "mongodb://127.0.0.1:27017"
    mongo_db: str = "3pin"
    redis_url: str = "redis://127.0.0.1:6379/0"
    allowed_workspace_roots: Annotated[list[str], NoDecode] = ["."]
    worktree_root: str | None = None
    api_token: SecretStr | None = None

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
