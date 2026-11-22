from __future__ import annotations

import os
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from aichiver.artifact_locator import ARTIFACT_OFFSET_LIMIT
from aichiver.authoring.llm import LLMConfig
from aichiver.capture_identity import CAPTURE_TIMEOUT_MAX_SECONDS
from aichiver.paths import (
    DEFAULT_LOCAL_ARTIFACT_ROOT,
    DEFAULT_PROJECT_ROOT,
    DEFAULT_SCRIPTS_ROOT,
)



def validation_summary(error: ValidationError) -> str:
    """Name each invalid configuration value without echoing its input."""

    return "; ".join(
        f"{'.'.join(map(str, item['loc'])) or '$'}: {item['msg'].removeprefix('Value error, ')}"
        for item in error.errors(include_url=False, include_input=False)
    )


def parse_database_url(value: str) -> URL:
    """Parse one SQLAlchemy URL without exposing rejected credentials."""

    try:
        url = make_url(value)
    except (ArgumentError, TypeError):
        raise ValueError("database URL must be a valid SQLAlchemy URL") from None
    return url


class ClientSettings(BaseSettings):
    """The only settings the live CLI reads to reach the serving application."""

    model_config = SettingsConfigDict(
        env_prefix="AICHIVER_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_origin: str = "http://localhost:8000"
    # Forwarded by the live CLI to the deployment's external auth layer.
    operator_authorization: SecretStr | None = None


class Settings(ClientSettings):
    app_name: str = "Aichiver"
    host: str = "::"
    port: int = 8000
    enforce_write_origin: bool = True
    console_only: bool = False
    replay_origin: str = "http://replay.localhost:8000"
    package_render_origin: str = "http://package-render.localhost:8000"
    package_render_maintenance_body: str = "This page is temporarily unavailable while its script is being updated."

    database_url: str = (
        "postgresql+psycopg://aichiver_app:change-me@localhost:5432/aichiver"
    )
    database_owner_role: str = "aichiver_owner"

    scripts_root: str = str(DEFAULT_SCRIPTS_ROOT)
    local_artifact_root: str = str(DEFAULT_LOCAL_ARTIFACT_ROOT)
    local_artifact_packfile_max_bytes: int = Field(
        default=10 * 1024 * 1024 * 1024,
        ge=1,
        lt=ARTIFACT_OFFSET_LIMIT,
    )
    topic_profile_path: str = "config/topic-profile.json"
    public_suffix_list_path: str | None = None
    tldextract_offline: bool = False

    learning_checkpoint_dir: str = "data/learning"
    page_encoder_dir: str = "data/models/potion-multilingual-128M"
    learning_checkpoint_every_updates: int = Field(default=200, gt=0)
    background_crawl_enabled: bool = True
    crawl_workers: int = Field(default=4, gt=0)
    # PostgreSQL-coordinated fixed-window cost admission, encoded as JSON in
    # environment configuration as [[duration_seconds, capacity], ...]. A
    # document costs 10 units and a known non-document costs 1.
    # (duration_seconds, capacity) windows, all enforced together per apex.
    crawl_apex_rate_limit_windows: tuple[tuple[int, int], ...] = ((30, 30), (3600, 500), (86400, 1500))
    crawl_apex_rate_limit_lock_timeout_seconds: float = Field(default=5.0, gt=0)
    sweep_min_round_interval_seconds: float = Field(default=60.0, ge=0)
    periodic_workers: int = Field(default=1, ge=0)
    default_request_timeout_seconds: float = Field(
        default=20.0,
        gt=0,
        le=CAPTURE_TIMEOUT_MAX_SECONDS,
        allow_inf_nan=False,
    )
    # Package authoring is the only Site-AI path with an OS resource boundary:
    # each agent process tree gets its own cgroup under this root. Trusted
    # package operations use independently cancellable script processes.
    site_ai_authoring_cgroup_root: str = "/sys/fs/cgroup/aichiver"
    site_ai_package_store_root: str = str(
        DEFAULT_PROJECT_ROOT.parent / ".aichiver-site-ai" / "package-store"
    )
    site_ai_authoring_run_root: str = str(
        DEFAULT_PROJECT_ROOT.parent / ".aichiver-site-ai" / "agent-runs"
    )
    # One Btrfs subvolume holding postgres/, artifacts/ and packages/.
    site_ai_snapshot_root: str | None = None
    site_ai_snapshot_max_exclusive_bytes: int = Field(default=8 * 1024**3, gt=0)
    site_ai_authoring_cleanup_seconds: float = Field(default=10.0, gt=0)
    site_ai_llm_queue_capacity: int = Field(default=128, gt=0)
    site_ai_llm_queue_low_watermark: int = Field(default=32, ge=0)
    site_ai_llm_sweep_batch_size: int = Field(default=256, gt=0)

    @model_validator(mode="after")
    def _validate_llm_queue(self) -> "Settings":
        if self.site_ai_llm_queue_low_watermark >= self.site_ai_llm_queue_capacity:
            raise ValueError("LLM queue low watermark must be below capacity")
        return self
    # JSON {"routes": [{"name", "url"}]} offered to authoring agents' tools.
    site_ai_authoring_proxy_pool_json: SecretStr = SecretStr('{"routes":[]}')
    # Initial database policy only; running calls use the saved scene policy.
    site_ai_llm_adapter: Literal["codex", "claude"] = "codex"
    site_ai_llm_model: str | None = None
    site_ai_llm_effort: str | None = None
    site_ai_turn_timeout_seconds: float = Field(default=5400.0, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _validate_browser_origins(self) -> "Settings":
        from aichiver.url_identity import canonical_origin

        origins = []
        for field_name in ("app_origin", "replay_origin", "package_render_origin"):
            try:
                normalized = canonical_origin(getattr(self, field_name).strip())
            except ValueError as exc:
                raise ValueError(f"{field_name} must be an absolute HTTP(S) origin without a path") from exc
            setattr(self, field_name, normalized)
            origins.append(normalized)
        if len(set(origins)) != len(origins):
            raise ValueError("browser origins must be pairwise distinct")
        return self

    @field_validator("crawl_apex_rate_limit_windows")
    @classmethod
    def _validate_rate_limit_windows(cls, value: tuple[tuple[int, int], ...]) -> tuple[tuple[int, int], ...]:
        from aichiver.capture.politeness.policy import normalize_windows

        return normalize_windows(value)

    @property
    def site_ai_llm(self) -> LLMConfig:
        """Resolve bootstrap defaults without validating unused defaults at startup."""
        model, effort = self.site_ai_llm_model, self.site_ai_llm_effort
        if self.site_ai_llm_adapter == "codex":
            model = "gpt-6.1-sol" if model is None else model
            effort = "max" if effort is None else effort
        elif model is None or effort is None:
            raise ValueError("Claude requires a site_ai_llm_model and a low..ultra site_ai_llm_effort")
        return LLMConfig(self.site_ai_llm_adapter, model, effort)

    @field_validator("database_owner_role")
    @classmethod
    def _validate_database_owner_role(cls, value: str) -> str:
        from aichiver.db.roles import validate_database_role_name

        return validate_database_role_name(value)

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        parse_database_url(value)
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


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


__all__ = [
    "ClientSettings",
    "Settings",
    "get_settings",
    "parse_database_url",
    "require_single_worker",
]


def require_single_worker() -> None:
    for name in ("WEB_CONCURRENCY", "UVICORN_WORKERS"):
        raw = os.environ.get(name)
        if raw is not None and raw != "1":
            raise ValueError(f"{name} must be 1; serve requires exactly one Uvicorn worker")
