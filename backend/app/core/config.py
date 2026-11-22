"""Application settings loaded from environment / .env (prefix ``BS_``)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"), env_prefix="BS_", extra="ignore"
    )

    # Paths
    storage_dir: Path = ROOT_DIR / "storage"
    database_url: str = ""  # default: sqlite file inside storage/db
    frontend_dist: Path = ROOT_DIR / "frontend" / "dist"

    # Server / LAN
    host: str = "0.0.0.0"
    port: int = 8000
    lan_guard: bool = True
    allow_networks: str = ""  # extra comma-separated CIDRs allowed to connect
    extra_origins: str = ""  # extra comma-separated CORS origins (dev)
    ssl_certfile: str = ""
    ssl_keyfile: str = ""

    # Auth
    session_days: int = 14
    cookie_name: str = "bs_session"
    login_max_failures: int = 5
    login_window_s: int = 60

    # Uploads / quotas
    chunk_size: int = 8 * 1024 * 1024
    max_upload_bytes: int = 4 * 1024 * 1024 * 1024
    max_clips_per_project: int = 150
    default_quota_gb: float = 50.0
    upload_expiry_hours: int = 48

    # Job queue concurrency (never unlimited)
    media_concurrency: int = 3
    analysis_concurrency: int = 4
    render_concurrency: int = 1
    preview_concurrency: int = 2
    maintenance_concurrency: int = 1
    max_active_jobs_per_user: int = 4
    job_memory_limit_mb: int = 6144
    heartbeat_stale_s: int = 30
    job_timeout_s: int = 6 * 3600

    # Resources
    min_free_disk_gb: float = 20.0
    max_ram_percent: float = 85.0
    max_ffmpeg_procs: int = 8
    render_threads: int = 8
    render_piece_parallel: int = 2
    encoder: str = "auto"  # auto | nvenc | cpu

    log_level: str = "INFO"

    @property
    def db_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.storage_dir / 'db' / 'beatsync.db').resolve()}"

    @property
    def default_quota_bytes(self) -> int:
        return int(self.default_quota_gb * 1024**3)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings() -> None:
    """Testing helper: drop the cached settings so env changes take effect."""
    get_settings.cache_clear()
