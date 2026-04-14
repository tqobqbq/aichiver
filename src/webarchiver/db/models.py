from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import (
    BrowserSessionStatus,
    CaptureStatus,
    CrawlJobStatus,
    DdlMode,
    FrontierStatus,
    ScriptStatus,
    TriggerType,
)
from webarchiver.db.session import Base


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class SoftDeleteMixin:
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class CreatedOnlyMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SchemeCode(CreatedOnlyMixin, Base):
    __tablename__ = "scheme_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, index=True)


class RequestMethodCode(CreatedOnlyMixin, Base):
    __tablename__ = "request_method_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, index=True)


class ContentTypeCode(CreatedOnlyMixin, Base):
    __tablename__ = "content_type_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255), unique=True, index=True)


class ApexDomain(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "apex_domains"
    __table_args__ = (UniqueConstraint("apex_hostname", name="uq_apex_domain_host"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_hostname: Mapped[str] = mapped_column(String(255), index=True)
    status: Mapped[str] = mapped_column(String(50), default="active")
    seen_http: Mapped[bool] = mapped_column(Boolean, default=False)
    seen_https: Mapped[bool] = mapped_column(Boolean, default=True)
    crawl_count: Mapped[int] = mapped_column(Integer, default=0)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class FullDomain(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "full_domains"
    __table_args__ = (UniqueConstraint("apex_domain_id", "subdomain", name="uq_full_domain_parts"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), index=True)
    subdomain: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)


class CrawlerScript(CreatedOnlyMixin, Base):
    __tablename__ = "crawler_scripts"

    id: Mapped[int] = mapped_column(primary_key=True)
    script_path: Mapped[str] = mapped_column(Text, unique=True, index=True)
    status: Mapped[ScriptStatus] = mapped_column(Enum(ScriptStatus, name="script_status"), default=ScriptStatus.DRAFT)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ScriptTrial(CreatedOnlyMixin, Base):
    __tablename__ = "script_trials"

    id: Mapped[int] = mapped_column(primary_key=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ddl_mode: Mapped[DdlMode] = mapped_column(Enum(DdlMode, name="ddl_mode"), default=DdlMode.SIMULATE)
    success: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    self_validation_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    validation_report_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ScriptRoute(CreatedOnlyMixin, Base):
    __tablename__ = "script_routes"
    __table_args__ = (Index("ix_script_routes_domain_status", "apex_domain", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain: Mapped[str] = mapped_column(String(255), index=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GetArtifact(CreatedOnlyMixin, SoftDeleteMixin, Base):
    __tablename__ = "get_artifacts"
    __table_args__ = (Index("ix_get_artifacts_size_hash", "size_bytes", "content_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    storage_path: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)


class PostArtifact(CreatedOnlyMixin, SoftDeleteMixin, Base):
    __tablename__ = "post_artifacts"
    __table_args__ = (Index("ix_post_artifacts_size_hash", "size_bytes", "content_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    storage_path: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)


class Url(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "urls"
    __table_args__ = (
        UniqueConstraint("full_domain_id", "scheme_code", "method_code", "path", name="uq_urls_domain_scheme_method_path"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    full_domain_id: Mapped[int] = mapped_column(ForeignKey("full_domains.id"), index=True)
    scheme_code: Mapped[int] = mapped_column(ForeignKey("scheme_codes.id"), index=True)
    method_code: Mapped[int] = mapped_column(ForeignKey("request_method_codes.id"), index=True)
    path: Mapped[str] = mapped_column(Text)
    original_url: Mapped[str] = mapped_column(Text)
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CrawlJob(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "crawl_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain_id: Mapped[int | None] = mapped_column(ForeignKey("apex_domains.id"), index=True, nullable=True)
    status: Mapped[CrawlJobStatus] = mapped_column(Enum(CrawlJobStatus, name="crawl_job_status"), default=CrawlJobStatus.PENDING)
    root_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    max_depth: Mapped[int] = mapped_column(Integer, default=3)
    max_urls: Mapped[int] = mapped_column(Integer, default=1000)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_progress_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CrawlFrontier(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "crawl_frontier"
    __table_args__ = (Index("ix_frontier_job_status_next", "crawl_job_id", "status", "next_eligible_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    crawl_job_id: Mapped[int | None] = mapped_column(ForeignKey("crawl_jobs.id"), index=True, nullable=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True)
    source_capture_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source_capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    depth: Mapped[int] = mapped_column(Integer, default=0)
    suggested_priority: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    should_render: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    status: Mapped[FrontierStatus] = mapped_column(Enum(FrontierStatus, name="frontier_status"), default=FrontierStatus.QUEUED)
    next_eligible_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0)


class GetCapture(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "get_captures"

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    artifact_id: Mapped[int | None] = mapped_column(ForeignKey("get_artifacts.id"), nullable=True)
    trigger_type: Mapped[TriggerType] = mapped_column(Enum(TriggerType, name="trigger_type"), default=TriggerType.SEED)
    status: Mapped[CaptureStatus] = mapped_column(Enum(CaptureStatus, name="capture_status"), default=CaptureStatus.PENDING)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    response_headers_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_credential_id: Mapped[int | None] = mapped_column(ForeignKey("session_credentials.id"), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PostCapture(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "post_captures"

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    request_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("post_artifacts.id"), nullable=True)
    response_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("get_artifacts.id"), nullable=True)
    trigger_type: Mapped[TriggerType] = mapped_column(Enum(TriggerType, name="trigger_type"), default=TriggerType.SEED)
    status: Mapped[CaptureStatus] = mapped_column(Enum(CaptureStatus, name="capture_status"), default=CaptureStatus.PENDING)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    response_headers_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_credential_id: Mapped[int | None] = mapped_column(ForeignKey("session_credentials.id"), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BrowserSession(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "browser_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    plugin_client_id: Mapped[str] = mapped_column(String(255), index=True)
    status: Mapped[BrowserSessionStatus] = mapped_column(
        Enum(BrowserSessionStatus, name="browser_session_status"), default=BrowserSessionStatus.ACTIVE
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BrowserSessionEvent(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "browser_session_events"
    __table_args__ = (UniqueConstraint("browser_session_id", "client_event_id", name="uq_browser_session_client_event"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    browser_session_id: Mapped[int] = mapped_column(ForeignKey("browser_sessions.id"), index=True)
    client_event_id: Mapped[str] = mapped_column(String(120), index=True)
    event_type: Mapped[str] = mapped_column(String(120), index=True)
    payload_json: Mapped[dict] = mapped_column(JSONB)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SessionCredential(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "session_credentials"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(120))
    encrypted_blob: Mapped[bytes] = mapped_column(LargeBinary)
    credential_format: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source_browser: Mapped[str | None] = mapped_column(String(120), nullable=True)
    has_cookies: Mapped[bool] = mapped_column(Boolean, default=True)
    has_local_storage: Mapped[bool] = mapped_column(Boolean, default=False)
    allowed_domains_json: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
