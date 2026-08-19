from __future__ import annotations

from functools import lru_cache
from dataclasses import dataclass
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from aichiver.artifact_locator import ARTIFACT_OFFSET_LIMIT
from aichiver.capture_identity import CAPTURE_TIMEOUT_MAX_SECONDS
from aichiver.integer_limits import SIGNED_INT16_MAX
from aichiver.paths import (
    DEFAULT_LOCAL_ARTIFACT_ROOT,
    DEFAULT_PROJECT_ROOT,
    DEFAULT_SCRIPTS_ROOT,
)
from aichiver.request_identity import (
    DEFAULT_MULTIPART_BOUNDARY,
    validate_multipart_boundary,
)


DEFAULT_SECRET_KEY = "change-me-in-production"


def parse_postgresql_database_url(value: str) -> URL:
    """Parse one PostgreSQL URL without exposing rejected credentials."""

    try:
        url = make_url(value)
    except (ArgumentError, TypeError):
        raise ValueError(
            "database URL must be a valid PostgreSQL SQLAlchemy URL"
        ) from None
    if url.get_backend_name() != "postgresql":
        raise ValueError("database URL must use the PostgreSQL backend")
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AICHIVER_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_name: str = "Aichiver"
    debug: bool = False
    local_readiness_mode: bool = False
    host: str = "0.0.0.0"
    port: int = 8000
    app_origin: str = "http://localhost:8000"
    replay_origin: str = "http://replay.localhost:8000"
    package_render_origin: str = "http://package-render.localhost:8000"

    database_url: str = (
        "postgresql+psycopg://aichiver_app:change-me@localhost:5432/aichiver"
    )
    database_owner_role: str = "aichiver_owner"

    secret_key: str = Field(default=DEFAULT_SECRET_KEY, min_length=8)
    access_token_ttl_seconds: int = 60 * 60 * 12

    scripts_root: str = str(DEFAULT_SCRIPTS_ROOT)
    local_artifact_root: str = str(DEFAULT_LOCAL_ARTIFACT_ROOT)
    local_artifact_packfile_max_bytes: int = Field(
        default=10 * 1024 * 1024 * 1024,
        ge=1,
        lt=ARTIFACT_OFFSET_LIMIT,
    )
    # Stable zero-config fallback for tests/local use. A deployment generates
    # and pins its own value before its first boundary-bearing capture.
    multipart_boundary: str = DEFAULT_MULTIPART_BOUNDARY
    topic_profile_path: str = "config/topic-profile.json"
    public_suffix_list_path: str | None = None
    tldextract_offline: bool = False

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
    # Active crawl plans: failure handling and dedicated scheduler capacity.
    plan_failure_retry_seconds: float = Field(default=3600.0, gt=0)
    plan_degraded_after: int = Field(default=5, gt=0, le=SIGNED_INT16_MAX)
    periodic_workers: int = Field(default=1, ge=0)
    default_request_timeout_seconds: float = Field(
        default=20.0,
        gt=0,
        le=CAPTURE_TIMEOUT_MAX_SECONDS,
        allow_inf_nan=False,
    )
    default_playwright_timeout_seconds: float = Field(
        default=30.0,
        gt=0,
        le=CAPTURE_TIMEOUT_MAX_SECONDS,
        allow_inf_nan=False,
    )

    # Package authoring is the only Site-AI path with an OS resource boundary.
    # Trusted package operations run directly in one disposable worker.
    site_ai_authoring_cgroup_root: str = "/sys/fs/cgroup/aichiver"
    site_ai_package_store_root: str = str(
        DEFAULT_PROJECT_ROOT.parent / ".aichiver-site-ai" / "package-store"
    )
    site_ai_authoring_run_root: str = str(
        DEFAULT_PROJECT_ROOT.parent / ".aichiver-site-ai" / "agent-runs"
    )
    site_ai_worker_owner: str = Field(default="site-ai-workflow", min_length=1, max_length=80)
    site_ai_authoring_cleanup_seconds: float = Field(default=10.0, gt=0)
    site_ai_workflow_reconcile_interval_seconds: float = Field(default=1.0, gt=0)
    site_ai_workflow_claim_ttl_seconds: float = Field(default=300.0, gt=0)
    site_ai_target_catalog_max_packages: int = Field(default=256, gt=0)
    site_ai_target_catalog_max_files: int = Field(default=32_768, gt=0)
    site_ai_target_catalog_max_source_bytes: int = Field(
        default=512 * 1024**2,
        gt=0,
    )
    site_ai_target_catalog_max_index_bytes: int = Field(
        default=2 * 1024**2,
        gt=0,
    )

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
    def _validate_browser_origins(self) -> "Settings":
        origins = []
        for field_name in (
            "app_origin",
            "replay_origin",
            "package_render_origin",
        ):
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
        if len(set(origins)) != len(origins):
            raise ValueError("browser origins must be pairwise distinct")
        return self

    @field_validator("multipart_boundary")
    @classmethod
    def _validate_multipart_boundary(cls, value: str) -> str:
        normalized = validate_multipart_boundary(value, fixed=True)
        if len(normalized) < 32:
            raise ValueError("multipart_boundary must contain at least 32 characters")
        return normalized

    @field_validator("database_owner_role")
    @classmethod
    def _validate_database_owner_role(cls, value: str) -> str:
        from aichiver.db.roles import validate_database_role_name

        return validate_database_role_name(value)

    @field_validator("database_url")
    @classmethod
    def _validate_postgresql_database_url(cls, value: str) -> str:
        parse_postgresql_database_url(value)
        return value

    @field_validator(
        "site_ai_authoring_cgroup_root",
        "site_ai_package_store_root",
        "site_ai_authoring_run_root",
    )
    @classmethod
    def _validate_site_ai_absolute_path(cls, value: str) -> str:
        from pathlib import Path

        path = Path(str(value).strip()).expanduser()
        if not path.is_absolute():
            raise ValueError("Site-AI production paths must be absolute")
        return str(path)


@dataclass(frozen=True, slots=True)
class ExecutionSettings:
    """Only the configuration needed by accepted-package execution."""

    database_url: str
    multipart_boundary: str
    local_artifact_root: str
    site_ai_package_store_root: str
    sweep_min_round_interval_seconds: float
    default_request_timeout_seconds: float
    default_playwright_timeout_seconds: float
    crawl_workers: int
    periodic_workers: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "ExecutionSettings":
        return cls(
            database_url=settings.database_url,
            multipart_boundary=settings.multipart_boundary,
            local_artifact_root=settings.local_artifact_root,
            site_ai_package_store_root=settings.site_ai_package_store_root,
            sweep_min_round_interval_seconds=settings.sweep_min_round_interval_seconds,
            default_request_timeout_seconds=settings.default_request_timeout_seconds,
            default_playwright_timeout_seconds=settings.default_playwright_timeout_seconds,
            crawl_workers=settings.crawl_workers,
            periodic_workers=settings.periodic_workers,
        )


@dataclass(frozen=True, slots=True)
class LearningSettings:
    """Only the configuration consumed by the dormant/optional learning plane."""

    database_url: str
    topic_profile_path: str
    frontier_model_path: str
    frontier_model_save_every_updates: int
    max_link_candidates_per_page: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "LearningSettings":
        return cls(
            database_url=settings.database_url,
            topic_profile_path=settings.topic_profile_path,
            frontier_model_path=settings.frontier_model_path,
            frontier_model_save_every_updates=settings.frontier_model_save_every_updates,
            max_link_candidates_per_page=settings.max_link_candidates_per_page,
        )


@dataclass(frozen=True, slots=True)
class AuthoringSettings:
    """Only the configuration needed by the authoring control plane."""

    database_url: str
    topic_profile_path: str
    scripts_root: str
    site_ai_authoring_cgroup_root: str
    site_ai_authoring_run_root: str
    site_ai_worker_owner: str
    site_ai_authoring_cleanup_seconds: float
    site_ai_workflow_reconcile_interval_seconds: float
    site_ai_workflow_claim_ttl_seconds: float
    site_ai_target_catalog_max_packages: int
    site_ai_target_catalog_max_files: int
    site_ai_target_catalog_max_source_bytes: int
    site_ai_target_catalog_max_index_bytes: int
    proxy_pool_enabled: bool
    proxy_cooldown_seconds: float

    @classmethod
    def from_settings(cls, settings: Settings) -> "AuthoringSettings":
        return cls(
            database_url=settings.database_url,
            topic_profile_path=settings.topic_profile_path,
            scripts_root=settings.scripts_root,
            site_ai_authoring_cgroup_root=settings.site_ai_authoring_cgroup_root,
            site_ai_authoring_run_root=settings.site_ai_authoring_run_root,
            site_ai_worker_owner=settings.site_ai_worker_owner,
            site_ai_authoring_cleanup_seconds=settings.site_ai_authoring_cleanup_seconds,
            site_ai_workflow_reconcile_interval_seconds=settings.site_ai_workflow_reconcile_interval_seconds,
            site_ai_workflow_claim_ttl_seconds=settings.site_ai_workflow_claim_ttl_seconds,
            site_ai_target_catalog_max_packages=settings.site_ai_target_catalog_max_packages,
            site_ai_target_catalog_max_files=settings.site_ai_target_catalog_max_files,
            site_ai_target_catalog_max_source_bytes=settings.site_ai_target_catalog_max_source_bytes,
            site_ai_target_catalog_max_index_bytes=settings.site_ai_target_catalog_max_index_bytes,
            proxy_pool_enabled=settings.proxy_pool_enabled,
            proxy_cooldown_seconds=settings.proxy_cooldown_seconds,
        )


def execution_settings(settings: Settings | None = None) -> ExecutionSettings:
    return ExecutionSettings.from_settings(settings or get_settings())


def learning_settings(settings: Settings | None = None) -> LearningSettings:
    return LearningSettings.from_settings(settings or get_settings())


def authoring_settings(settings: Settings | None = None) -> AuthoringSettings:
    return AuthoringSettings.from_settings(settings or get_settings())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


__all__ = [
    "AuthoringSettings",
    "DEFAULT_SECRET_KEY",
    "ExecutionSettings",
    "LearningSettings",
    "Settings",
    "authoring_settings",
    "execution_settings",
    "get_settings",
    "learning_settings",
    "parse_postgresql_database_url",
]
