from __future__ import annotations

from functools import lru_cache

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from webarchiver.paths import (
    DEFAULT_GENERATED_SCRIPTS_DIR,
    DEFAULT_LOCAL_ARTIFACT_ROOT,
    DEFAULT_ROUTER_FILE_PATH,
    DEFAULT_SCRIPTS_ROOT,
)


DEFAULT_SECRET_KEY = "change-me-in-production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="WEBARCHIVER_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "WebArchiver"
    debug: bool = False
    local_readiness_mode: bool = False
    host: str = "0.0.0.0"
    port: int = 8000

    database_url: str = "postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver"
    trial_database_url: str | None = None
    enable_trial_db_role_isolation: bool = False
    trial_db_role_name: str | None = None

    secret_key: str = Field(default=DEFAULT_SECRET_KEY, min_length=8)
    access_token_ttl_seconds: int = 60 * 60 * 12

    s3_bucket: str = "webarchiver-artifacts"
    s3_region: str = "us-east-1"
    s3_endpoint_url: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    s3_use_ssl: bool = True

    scripts_root: str = str(DEFAULT_SCRIPTS_ROOT)
    generated_scripts_dir: str = str(DEFAULT_GENERATED_SCRIPTS_DIR)
    router_file_path: str = str(DEFAULT_ROUTER_FILE_PATH)
    local_artifact_root: str = str(DEFAULT_LOCAL_ARTIFACT_ROOT)
    topic_profile_path: str = "config/topic-profile.json"

    default_workspace_name: str = "default"
    max_link_candidates_per_page: int = 500
    default_request_timeout_seconds: float = 20.0
    default_playwright_timeout_seconds: float = 30.0
    route_cache_ttl_seconds: float = 5.0
    worker_max_processes: int = Field(default=2, gt=0)
    worker_capture_timeout_seconds: float = Field(default=30.0, gt=0)
    worker_apply_schema_timeout_seconds: float = Field(default=30.0, gt=0)
    worker_memory_limit_mb: int = Field(default=2048, gt=0)

    @model_validator(mode="after")
    def _validate_trial_db_role_isolation(self) -> "Settings":
        if self.enable_trial_db_role_isolation and not (self.trial_database_url or "").strip():
            raise ValueError("trial_database_url is required when enable_trial_db_role_isolation is true")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
