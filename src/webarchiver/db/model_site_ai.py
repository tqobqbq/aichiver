from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.model_base import Base, BigIntPk, JSONB, SoftDeleteMixin, TimestampMixin


class ApexDomain(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "apex_domains"
    __table_args__ = (UniqueConstraint("apex_hostname", name="uq_apex_domain_host"),)

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_hostname: Mapped[str] = mapped_column(String(255), index=True)
    status: Mapped[str] = mapped_column(String(50), default="active")
    seen_http: Mapped[bool] = mapped_column(Boolean, default=False)
    seen_https: Mapped[bool] = mapped_column(Boolean, default=True)
    crawl_count: Mapped[int] = mapped_column(Integer, default=0)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    site_ai_generation_attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    route_script_id: Mapped[int] = mapped_column(BigIntPk, default=0, nullable=False)
    notes_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ApexRateLimitWindow(Base):
    """One database-clock fixed window shared by every crawler process."""

    __tablename__ = "apex_rate_limit_windows"
    __table_args__ = (
        CheckConstraint("duration_ns > 0", name="ck_apex_rate_limit_duration_positive"),
        CheckConstraint("used_cost >= 0", name="ck_apex_rate_limit_used_cost_nonnegative"),
        CheckConstraint(
            "window_ends_at > window_started_at",
            name="ck_apex_rate_limit_window_order",
        ),
        Index("ix_apex_rate_limit_windows_end", "window_ends_at"),
    )

    apex_hostname: Mapped[str] = mapped_column(String(255), primary_key=True)
    duration_ns: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    window_ends_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    used_cost: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SiteAiPackage(TimestampMixin, Base):
    __tablename__ = "site_ai_packages"
    __table_args__ = (
        Index("ix_site_ai_packages_apex_status", "apex_domain_id", "status"),
        Index("ix_site_ai_packages_script", "script_id"),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False, index=True)
    script_id: Mapped[int | None] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=True)
    apex_hostname: Mapped[str] = mapped_column(String(255), nullable=False)
    package_path: Mapped[str] = mapped_column(Text, nullable=False)
    package_version: Mapped[str] = mapped_column(String(120), default="draft", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="staging", nullable=False)
    staging_run_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    consecutive_successes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rewrite_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    manifest_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    contract_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    change_plan_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    failure_summary_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    candidate_git_ref: Mapped[str | None] = mapped_column(String(120), nullable=True)
    approved_git_commit: Mapped[str | None] = mapped_column(String(64), nullable=True)
    production_success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    review_checkpoint_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class SiteAiTrialRun(TimestampMixin, Base):
    __tablename__ = "site_ai_trial_runs"
    __table_args__ = (Index("ix_site_ai_trial_runs_package_status", "site_package_id", "status"),)

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    site_package_id: Mapped[int] = mapped_column(ForeignKey("site_ai_packages.id"), nullable=False, index=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False, index=True)
    script_id: Mapped[int | None] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=True)
    staging_run_id: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="running", nullable=False)
    executed_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    successful_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    consecutive_successes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rewrite_attempt: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    acceptance_status: Mapped[str] = mapped_column(String(64), default="not_evaluated", nullable=False)
    acceptance_reason: Mapped[str] = mapped_column(String(120), default="no_trial_urls_executed", nullable=False)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SiteAiRecordView(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "site_ai_record_views"
    __table_args__ = (
        Index(
            "uq_site_ai_record_stage_key",
            "site_package_id",
            "stage",
            "staging_run_id",
            "record_type",
            "record_key",
            unique=True,
            postgresql_where=text("is_deleted IS false"),
            sqlite_where=text("is_deleted IS 0"),
        ),
        Index("ix_site_ai_records_apex_stage_url", "apex_domain_id", "stage", "source_url"),
        Index("ix_site_ai_records_package_stage", "site_package_id", "stage"),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False, index=True)
    site_package_id: Mapped[int] = mapped_column(ForeignKey("site_ai_packages.id"), nullable=False, index=True)
    script_id: Mapped[int | None] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=True)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    record_key: Mapped[str] = mapped_column(Text, nullable=False)
    record_type: Mapped[str] = mapped_column(String(120), nullable=False)
    stage: Mapped[str] = mapped_column(String(16), nullable=False)
    staging_run_id: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    record_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    artifact_refs_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ProxyEndpoint(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "proxy_endpoints"
    __table_args__ = (UniqueConstraint("proxy_url", name="uq_proxy_endpoints_url"),)

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    proxy_url: Mapped[str] = mapped_column(String(500), nullable=False)
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    weight: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    health: Mapped[str] = mapped_column(String(16), default="unknown", nullable=False)
    success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ApexSession(TimestampMixin, Base):
    __tablename__ = "apex_sessions"
    __table_args__ = (UniqueConstraint("apex_domain_id", name="uq_apex_sessions_apex"),)

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), index=True, nullable=False)
    cookies_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    sticky_proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxy_endpoints.id"), nullable=True)
    auth_state: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    tier_floor: Mapped[str] = mapped_column(String(24), default="requests", nullable=False)
    flags_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    cookies_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ApexCredential(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "apex_credentials"
    __table_args__ = (UniqueConstraint("apex_domain_id", "is_deleted", name="uq_apex_credentials_apex"),)

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), index=True, nullable=False)
    login_url: Mapped[str] = mapped_column(Text, nullable=False)
    login_kind: Mapped[str] = mapped_column(String(16), default="form_post", nullable=False)
    username_field: Mapped[str | None] = mapped_column(String(120), nullable=True)
    password_field: Mapped[str | None] = mapped_column(String(120), nullable=True)
    extra_fields_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    username_enc: Mapped[str] = mapped_column(Text, nullable=False)
    secret_enc: Mapped[str] = mapped_column(Text, nullable=False)
    success_markers_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
