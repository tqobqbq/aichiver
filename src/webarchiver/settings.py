from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from webarchiver.paths import (
    DEFAULT_GENERATED_SCRIPTS_DIR,
    DEFAULT_LOCAL_ARTIFACT_ROOT,
    DEFAULT_SCRIPTS_ROOT,
)
from webarchiver.request_identity import (
    DEFAULT_MULTIPART_BOUNDARY,
    validate_multipart_boundary,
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
    app_origin: str = "http://localhost:8000"
    replay_origin: str = "http://replay.localhost:8000"

    database_url: str = "postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver"
    trial_database_url: str | None = None
    enable_trial_db_role_isolation: bool = False
    trial_db_role_name: str | None = None

    secret_key: str = Field(default=DEFAULT_SECRET_KEY, min_length=8)
    access_token_ttl_seconds: int = 60 * 60 * 12

    scripts_root: str = str(DEFAULT_SCRIPTS_ROOT)
    generated_scripts_dir: str = str(DEFAULT_GENERATED_SCRIPTS_DIR)
    local_artifact_root: str = str(DEFAULT_LOCAL_ARTIFACT_ROOT)
    local_artifact_packfile_max_bytes: int = Field(default=10 * 1024 * 1024 * 1024, gt=0)
    # Stable zero-config fallback for tests/local use. A deployment generates
    # and pins its own value before the first multipart POST capture.
    multipart_boundary: str = DEFAULT_MULTIPART_BOUNDARY
    topic_profile_path: str = "config/topic-profile.json"

    default_workspace_name: str = "default"
    max_link_candidates_per_page: int = 500
    frontier_model_path: str = "data/frontier-visible-dom-v1.waft"
    frontier_model_save_every_updates: int = Field(default=200, gt=0)
    crawl_workers: int = Field(default=4, gt=0)
    # PostgreSQL-coordinated fixed-window cost admission, encoded as JSON in
    # environment configuration as [[duration_seconds, capacity], ...]. A
    # document costs 10 units and a known non-document costs 1.
    crawl_apex_rate_limit_windows: tuple[tuple[float, int], ...] = (
        (30.0, 30),
        (3600.0, 500),
        (86400.0, 1500),
    )
    crawl_apex_rate_limit_lock_timeout_seconds: float = Field(default=5.0, gt=0)
    sweep_min_round_interval_seconds: float = Field(default=60.0, ge=0)
    # Active crawl plans: per-invocation slice budgets and failure handling.
    plan_max_fetches: int = Field(default=200, gt=0)
    plan_max_seconds: float = Field(default=300.0, gt=0)
    plan_failure_retry_seconds: float = Field(default=3600.0, gt=0)
    plan_degraded_after: int = Field(default=5, gt=0)
    plan_workers: int = Field(default=1, ge=0)
    # A plan slice runs in a killable subprocess on production scheduler
    # paths.  The bounds are platform policy; per-run/manifest overrides are
    # accepted only inside them.
    plan_process_isolation: bool = True
    plan_process_timeout_seconds: float = Field(default=900.0, gt=0)
    plan_process_timeout_min_seconds: float = Field(default=1.0, gt=0)
    plan_process_timeout_max_seconds: float = Field(default=86400.0, gt=0)
    plan_process_startup_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        le=300.0,
    )
    plan_process_no_progress_timeout_seconds: float | None = Field(default=120.0, gt=0)
    plan_process_no_progress_min_seconds: float = Field(default=1.0, gt=0)
    plan_process_no_progress_max_seconds: float = Field(default=86400.0, gt=0)
    plan_process_terminate_grace_seconds: float = Field(default=2.0, ge=0)
    # 10^5–10^6 registered packages live on disk; only the hot working set of
    # loaded script modules may stay in memory.
    script_module_cache_entries: int = Field(default=4096, gt=0)
    default_request_timeout_seconds: float = 20.0
    default_playwright_timeout_seconds: float = 30.0
    script_url_buffer_max_rows: int = Field(default=256, gt=0)
    script_url_buffer_max_bytes: int = Field(default=1024 * 1024, gt=0)
    script_url_transaction_max_rows: int = Field(default=4096, gt=0)
    script_url_transaction_max_bytes: int = Field(default=16 * 1024 * 1024, gt=0)
    script_url_buffer_max_delay_ms: int = Field(default=100, gt=0)
    script_url_read_cache_entries: int = Field(default=2048, gt=0)
    script_url_read_cache_max_bytes: int = Field(default=1024 * 1024, gt=0)
    script_url_read_cache_ttl_seconds: float = Field(default=1.0, gt=0)
    script_capture_transaction_max_rows: int = Field(default=4096, gt=0)
    script_artifact_trace_max_rows: int = Field(default=16_384, gt=0)
    worker_max_processes: int = Field(default=2, gt=0)
    worker_capture_timeout_seconds: float = Field(default=30.0, gt=0)
    worker_apply_schema_timeout_seconds: float = Field(default=30.0, gt=0)
    worker_terminate_grace_seconds: float = Field(default=2.0, ge=0)
    worker_memory_limit_mb: int = Field(default=2048, gt=0)

    # --- Fetch-escalation / anti-bot pipeline (g5) ---------------------------
    # The pipeline runs by default; each capability stays inert until its inputs
    # exist (no proxy rows -> direct fetch; no solver key -> Playwright-only; no
    # credentials -> no login). External solvers are opt-in via the keys below.
    escalation_enabled: bool = True
    escalation_max_tiers: int = Field(default=4, gt=0)
    escalation_tier_floor_decay_successes: int = Field(default=5, gt=0)
    default_user_agent: str | None = None
    proxy_pool_enabled: bool = False
    proxy_cooldown_seconds: float = Field(default=300.0, ge=0)
    credential_encryption_key: str | None = None
    flaresolverr_endpoint: str | None = None
    twocaptcha_api_key: str | None = None
    capsolver_api_key: str | None = None

    @model_validator(mode="after")
    def _validate_replay_origins(self) -> "Settings":
        origins = []
        for field_name in ("app_origin", "replay_origin"):
            raw = str(getattr(self, field_name)).strip().rstrip("/")
            parsed = urlsplit(raw)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(f"{field_name} must be an absolute HTTP(S) origin without a path")
            setattr(self, field_name, raw)
            origins.append(
                (
                    parsed.scheme.casefold(),
                    parsed.hostname.casefold(),
                    parsed.port or (443 if parsed.scheme == "https" else 80),
                )
            )
        if origins[0] == origins[1]:
            raise ValueError("app_origin and replay_origin must be different origins")
        return self

    @model_validator(mode="after")
    def _validate_trial_db_role_isolation(self) -> "Settings":
        if self.enable_trial_db_role_isolation and not (self.trial_database_url or "").strip():
            raise ValueError("trial_database_url is required when enable_trial_db_role_isolation is true")
        return self

    @field_validator("multipart_boundary")
    @classmethod
    def _validate_multipart_boundary(cls, value: str) -> str:
        normalized = validate_multipart_boundary(value, fixed=True)
        if len(normalized) < 32:
            raise ValueError("multipart_boundary must contain at least 32 characters")
        return normalized

    @model_validator(mode="after")
    def _validate_plan_process_limits(self) -> "Settings":
        if self.plan_process_timeout_max_seconds < self.plan_process_timeout_min_seconds:
            raise ValueError("plan_process_timeout_max_seconds must be >= min")
        if not self.plan_process_timeout_min_seconds <= self.plan_process_timeout_seconds <= self.plan_process_timeout_max_seconds:
            raise ValueError("plan_process_timeout_seconds must be within configured bounds")
        if self.plan_process_no_progress_max_seconds < self.plan_process_no_progress_min_seconds:
            raise ValueError("plan_process_no_progress_max_seconds must be >= min")
        if self.plan_process_no_progress_timeout_seconds is not None:
            if not self.plan_process_no_progress_min_seconds <= self.plan_process_no_progress_timeout_seconds <= self.plan_process_no_progress_max_seconds:
                raise ValueError("plan_process_no_progress_timeout_seconds must be within configured bounds")
        return self

    @model_validator(mode="after")
    def _validate_script_url_write_limits(self) -> "Settings":
        if self.script_url_transaction_max_rows < self.script_url_buffer_max_rows:
            raise ValueError(
                "script_url_transaction_max_rows must cover one complete URL batch"
            )
        if self.script_url_transaction_max_bytes < self.script_url_buffer_max_bytes:
            raise ValueError(
                "script_url_transaction_max_bytes must cover one complete URL batch"
            )
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
