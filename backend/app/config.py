"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Repo root is <repo>/backend/app/config.py -> parents[2]
_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENV_FILES = (".env", str(_REPO_ROOT / ".env"))


class Settings(BaseSettings):
    """Runtime settings for LocalPilot."""

    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # OpenAI-compatible local LLM endpoint
    llm_base_url: str = Field(default="http://127.0.0.1:8080/v1")
    llm_api_key: str = Field(default="local-dummy-key")
    llm_model: str = Field(default="qwen2.5-coder-32b-instruct")

    # Single target Git repository managed by LocalPilot
    target_project_dir: str = Field(default=".")

    # Server & database settings
    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8000)
    database_path: str = Field(default="./backend/data/local_pilot.db")
    data_dir: str = Field(default="./backend/data")
    cors_origins: str = Field(default="*")

    # Agent & tool execution tuning
    llm_stream: bool = Field(default=True)
    llm_temperature: float = Field(default=0.2)
    llm_timeout_sec: float = Field(default=180.0)
    command_timeout_sec: float = Field(default=60.0)
    command_output_tail_lines: int = Field(default=100)
    max_agent_steps: int = Field(default=30)

    # Optional override for built frontend directory
    frontend_dist_dir: str = Field(default=str(_REPO_ROOT / "frontend" / "dist"))

    # Phase 2: Tailscale live preview & multi-project settings
    tailscale_host: str = Field(default="")
    preview_scheme: str = Field(default="http")
    allowed_project_roots: str = Field(default="")
    background_startup_wait_sec: float = Field(default=8.0)

    @property
    def target_project_path(self) -> Path:
        return Path(self.target_project_dir).expanduser().resolve()

    @property
    def database_file_path(self) -> Path:
        return Path(self.database_path).expanduser().resolve()

    @property
    def data_dir_path(self) -> Path:
        return Path(self.data_dir).expanduser().resolve()

    @property
    def cors_origin_list(self) -> list[str]:
        raw = self.cors_origins.strip()
        if not raw or raw == "*":
            return ["*"]
        return [item.strip() for item in raw.split(",") if item.strip()]

    @property
    def allowed_project_root_paths(self) -> list[Path]:
        raw = self.allowed_project_roots.strip()
        if not raw:
            return []
        return [
            Path(item.strip()).expanduser().resolve()
            for item in raw.split(",")
            if item.strip()
        ]
