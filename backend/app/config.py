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

    # Optional legacy single target Git repository path
    target_project_dir: str = Field(default="")

    # Server & database settings
    host: str = Field(default="0.0.0.0")
    port: int = Field(default=8000)
    https_enabled: bool = Field(default=False)
    https_host: str = Field(default="0.0.0.0")
    https_port: int = Field(default=8443)
    tls_cert_file: str = Field(default="")
    tls_key_file: str = Field(default="")
    tls_ca_cert_file: str = Field(default="")
    tls_lan_host: str = Field(default="")
    database_path: str = Field(default="./backend/data/local_pilot.db")
    data_dir: str = Field(default="./backend/data")
    cors_origins: str = Field(default="*")

    # Agent & tool execution tuning
    llm_stream: bool = Field(default=True)
    llm_temperature: float = Field(default=0.2)
    llm_timeout_sec: float = Field(default=600.0)
    # Model context window in tokens (0 = unknown -> conservative legacy defaults).
    llm_context_window_tokens: int = Field(default=0)
    command_timeout_sec: float = Field(default=60.0)
    command_output_tail_lines: int = Field(default=100)
    max_agent_steps: int = Field(default=80)

    # Optional override for built frontend directory
    frontend_dist_dir: str = Field(default=str(_REPO_ROOT / "frontend" / "dist"))

    # Live preview & workspace projects
    tailscale_host: str = Field(default="")
    preview_scheme: str = Field(default="http")
    pwa_name: str = Field(default="LocalPilot")
    pwa_name_lan: str = Field(default="LocalPilot LAN")
    pwa_name_tailscale: str = Field(default="LocalPilot TS")
    project_base_dir: str = Field(default="")
    allowed_project_roots: str = Field(default="")
    background_startup_wait_sec: float = Field(default=8.0)

    # Model switching, context compression, STT fallback & Web Push
    llm_plan_model: str = Field(default="")
    llm_available_models: str = Field(default="")

    context_compress_enabled: bool = Field(default=True)
    # None = derive from llm_context_window_tokens (or 24000 when unknown).
    context_compress_char_threshold: int | None = Field(default=None)
    context_compress_window_ratio: float = Field(default=0.6)
    context_compress_min_messages: int = Field(default=12)
    context_compress_keep_recent: int = Field(default=6)

    stt_base_url: str = Field(default="")
    stt_api_key: str = Field(default="local-dummy-key")
    stt_model: str = Field(default="whisper-1")

    push_enabled: bool = Field(default=True)
    vapid_public_key: str = Field(default="")
    vapid_private_key: str = Field(default="")
    vapid_subject: str = Field(default="mailto:localpilot@localhost")

    @property
    def context_scale(self) -> int:
        """Multiplier for tool output defaults, 1 (<=32K window) .. 16 (>=512K)."""
        if self.llm_context_window_tokens <= 0:
            return 1
        return max(1, min(16, self.llm_context_window_tokens // 32768))

    @property
    def effective_compress_char_threshold(self) -> int:
        if self.context_compress_char_threshold is not None:
            return max(1, self.context_compress_char_threshold)
        if self.llm_context_window_tokens > 0:
            ratio = min(0.95, max(0.1, self.context_compress_window_ratio))
            # ~3 characters per token (conservative for Japanese and code).
            return max(24000, int(self.llm_context_window_tokens * 3 * ratio))
        return 24000

    @property
    def effective_command_tail_lines(self) -> int:
        return self.command_output_tail_lines * self.context_scale

    @property
    def has_target_project_dir(self) -> bool:
        return bool(self.target_project_dir.strip())

    @property
    def target_project_path(self) -> Path:
        if self.has_target_project_dir:
            return Path(self.target_project_dir.strip()).expanduser().resolve()
        return self.project_base_path

    @property
    def database_file_path(self) -> Path:
        return Path(self.database_path).expanduser().resolve()

    @property
    def data_dir_path(self) -> Path:
        return Path(self.data_dir).expanduser().resolve()

    @property
    def certs_dir_path(self) -> Path:
        return self.data_dir_path / "certs"

    @property
    def tls_ca_cert_path(self) -> Path:
        raw = self.tls_ca_cert_file.strip()
        if raw:
            return Path(raw).expanduser().resolve()
        return self.certs_dir_path / "localpilot-ca.crt"

    @property
    def tls_cert_path(self) -> Path:
        raw = self.tls_cert_file.strip()
        if raw:
            return Path(raw).expanduser().resolve()
        return self.certs_dir_path / "localpilot-server.crt"

    @property
    def tls_key_path(self) -> Path:
        raw = self.tls_key_file.strip()
        if raw:
            return Path(raw).expanduser().resolve()
        return self.certs_dir_path / "localpilot-server.key"

    @property
    def is_https_configured(self) -> bool:
        return (
            self.https_enabled
            and self.https_port > 0
            and self.tls_cert_path.is_file()
            and self.tls_key_path.is_file()
        )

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

    @property
    def project_base_path(self) -> Path:
        raw = self.project_base_dir.strip()
        if raw:
            return Path(raw).expanduser().resolve()
        if self.allowed_project_root_paths:
            return self.allowed_project_root_paths[0]
        if self.has_target_project_dir:
            target = Path(self.target_project_dir.strip()).expanduser().resolve()
            return target.parent if target.parent != target else target
        return (Path.home() / "projects").resolve()

    @property
    def available_models_list(self) -> list[str]:
        raw = self.llm_available_models.strip()
        if not raw:
            return []
        return [item.strip() for item in raw.split(",") if item.strip()]
