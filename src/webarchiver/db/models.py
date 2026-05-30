from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import (
    CaptureStatus,
    DdlMode,
    RoutePackageTrialStatus,
    ScriptStatus,
    TopicPageLabel,
    TopicTermApprovalStatus,
    TriggerType,
)
from webarchiver.db.session import Base


def _enum_values(enum_cls: type) -> list[str]:
    return [member.value for member in enum_cls]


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
    status: Mapped[ScriptStatus] = mapped_column(
        Enum(ScriptStatus, name="script_status", values_callable=_enum_values),
        default=ScriptStatus.DRAFT,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ScriptTrial(CreatedOnlyMixin, Base):
    __tablename__ = "script_trials"

    id: Mapped[int] = mapped_column(primary_key=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ddl_mode: Mapped[DdlMode] = mapped_column(
        Enum(DdlMode, name="ddl_mode", values_callable=_enum_values),
        default=DdlMode.SIMULATE,
    )
    success: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    self_validation_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    validation_report_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


@dataclass(slots=True)
class GeneratedScriptRun:
    """In-memory summary for the current AI script generation flow.

    Detailed generated-script run, benchmark, and prompt audit tables were removed
    to keep generation state ephemeral. Existing downstream records may still keep
    integer run markers for correlation, but they no longer point at a run table.
    """

    id: int
    script_id: int | None = None
    provider: str | None = None
    pipeline_stage: str | None = None
    status: str | None = None
    model: str | None = None
    provider_id: str | None = None
    provider_name: str | None = None
    base_url: str | None = None
    wire_api: str | None = None
    acceptance_status: str | None = None
    acceptance_reason: str | None = None
    samples_json: list | None = None
    sample_summaries_json: list | None = None
    profile_json: dict | None = None
    generation_json: dict | None = None
    evaluation_json: dict | None = None
    registration_json: dict | None = None
    lineage_json: dict | None = None
    created_at: datetime | None = None


class GeneratedSiteCrawler(TimestampMixin, Base):
    __tablename__ = "generated_site_crawlers"
    __table_args__ = (
        UniqueConstraint("crawler_key", name="uq_generated_site_crawlers_crawler_key"),
        Index("ix_generated_site_crawlers_status_next_due", "status", "next_due_at"),
        Index(
            "ix_generated_site_crawlers_schedule_due",
            "status",
            "schedule_status",
            "review_status",
            "next_due_at",
        ),
        Index("ix_generated_site_crawlers_script_status", "script_id", "status"),
        Index("ix_generated_site_crawlers_apex_status", "apex_domain_id", "status"),
        Index("ix_generated_site_crawlers_review_status", "review_status", "updated_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    crawler_key: Mapped[str] = mapped_column(String(255), nullable=False)
    apex_domain_id: Mapped[int | None] = mapped_column(ForeignKey("apex_domains.id"), nullable=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=False)
    latest_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    route_package_id: Mapped[int | None] = mapped_column(ForeignKey("domain_route_packages.id"), nullable=True)
    site_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    deployment_status: Mapped[str] = mapped_column(String(64), default="not_deployed", nullable=False)
    schedule_status: Mapped[str] = mapped_column(String(32), default="inactive", nullable=False)
    review_status: Mapped[str] = mapped_column(String(32), default="unreviewed", nullable=False)
    scope_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    seed_urls_json: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    topic_objective_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    schedule_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    field_schema_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    quality_slo_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    storage_policy_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedSiteCrawlerPayload(CreatedOnlyMixin, Base):
    __tablename__ = "generated_site_crawler_payloads"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_generated_site_crawler_payloads_idempotency_key"),
        Index("ix_generated_site_crawler_payloads_crawler_created", "site_crawler_id", "created_at"),
        Index("ix_generated_site_crawler_payloads_run_decision", "generated_run_id", "storage_decision"),
        Index("ix_generated_site_crawler_payloads_digest", "payload_digest", "payload_size_bytes"),
        Index(
            "ix_generated_site_crawler_payloads_signature",
            "site_crawler_id",
            "content_signature",
            "storage_decision",
        ),
        Index(
            "ix_generated_site_crawler_payloads_global_signature",
            "content_signature",
            "storage_decision",
            "created_at",
        ),
        Index("ix_generated_site_crawler_payloads_duplicate_of", "duplicate_of_payload_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    site_crawler_id: Mapped[int] = mapped_column(ForeignKey("generated_site_crawlers.id"), nullable=False)
    generated_run_id: Mapped[int] = mapped_column(Integer, nullable=False)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=False)
    source_capture_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source_capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    payload_storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_digest: Mapped[str | None] = mapped_column(String(71), nullable=True)
    payload_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload_content_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    payload_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_role: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_storage_backend: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_hash_algorithm: Mapped[str] = mapped_column(String(32), nullable=False)
    content_signature_algorithm: Mapped[str | None] = mapped_column(String(64), nullable=True)
    content_signature: Mapped[str | None] = mapped_column(String(71), nullable=True)
    duplicate_of_payload_id: Mapped[int | None] = mapped_column(
        ForeignKey("generated_site_crawler_payloads.id"),
        nullable=True,
    )
    near_duplicate_decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    storage_decision: Mapped[str] = mapped_column(String(32), nullable=False)
    decision_reason: Mapped[str] = mapped_column(String(120), nullable=False)
    template_noise_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    source_response_digest: Mapped[str | None] = mapped_column(String(71), nullable=True)
    schema_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    selector_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    storage_policy_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    provenance_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ArtifactFile(Base):
    __tablename__ = "artifact_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    written_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)


class Artifact(CreatedOnlyMixin, SoftDeleteMixin, Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("size_bytes", "content_hash", name="uq_artifacts_size_hash"),
        Index("ix_artifacts_file_offset", "file_id", "offset"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("artifact_files.id"), index=True, nullable=False)
    offset: Mapped[int] = mapped_column(BigInteger, nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(32), index=True, nullable=False)

    @property
    def storage_path(self) -> str:
        return f"artifact-pack://{self.file_id}/{self.offset}/{self.size_bytes}"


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
    last_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class GetCapture(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "get_captures"

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id"), nullable=True)
    trigger_type: Mapped[TriggerType] = mapped_column(
        Enum(TriggerType, name="trigger_type", values_callable=_enum_values),
        default=TriggerType.SEED,
    )
    status: Mapped[CaptureStatus] = mapped_column(
        Enum(CaptureStatus, name="capture_status", values_callable=_enum_values),
        default=CaptureStatus.PENDING,
    )
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PostCapture(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "post_captures"

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    request_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id"), nullable=True)
    response_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id"), nullable=True)
    trigger_type: Mapped[TriggerType] = mapped_column(
        Enum(TriggerType, name="trigger_type", values_callable=_enum_values),
        default=TriggerType.SEED,
    )
    status: Mapped[CaptureStatus] = mapped_column(
        Enum(CaptureStatus, name="capture_status", values_callable=_enum_values),
        default=CaptureStatus.PENDING,
    )
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ReplayUrlkeyCaptureIndex(TimestampMixin, Base):
    __tablename__ = "replay_urlkey_capture_index"
    __table_args__ = (
        UniqueConstraint("capture_kind", "capture_id", name="uq_replay_urlkey_capture_index_capture"),
        Index(
            "ix_replay_urlkey_capture_index_lookup",
            "urlkey_hash_prefix",
            "urlkey",
            "timestamp",
            "capture_kind",
            "capture_id",
        ),
        Index("ix_replay_urlkey_capture_index_capture_datetime", "capture_datetime"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    urlkey_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    urlkey: Mapped[str] = mapped_column(Text, nullable=False)
    timestamp: Mapped[str] = mapped_column(String(14), nullable=False)
    capture_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    capture_id: Mapped[int] = mapped_column(Integer, nullable=False)
    url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mime: Mapped[str | None] = mapped_column(String(255), nullable=True)
    digest: Mapped[str | None] = mapped_column(String(64), nullable=True)


class CrawlJob(TimestampMixin, Base):
    __tablename__ = "crawl_jobs"
    __table_args__ = (
        Index("ix_crawl_jobs_status_created", "status", "created_at"),
        Index("ix_crawl_jobs_name", "name"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    topic: Mapped[str | None] = mapped_column(String(160), nullable=True)
    objective: Mapped[str | None] = mapped_column(Text, nullable=True)
    frontier_strategy: Mapped[str] = mapped_column(String(64), default="single-topic-best-first", nullable=False)
    scorer_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    policy_snapshot_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    seed_urls_json: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stop_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)


class FrontierAttempt(TimestampMixin, Base):
    __tablename__ = "frontier_attempts"
    __table_args__ = (
        Index("ix_frontier_attempts_job_created", "crawl_job_id", "created_at"),
        Index("ix_frontier_attempts_url_created", "url_id", "created_at"),
        Index("ix_frontier_attempts_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    crawl_job_id: Mapped[int] = mapped_column(ForeignKey("crawl_jobs.id"), index=True, nullable=False)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True, nullable=False)
    topic_frontier_state_id: Mapped[int | None] = mapped_column(
        ForeignKey("topic_frontier_states.id"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(64), default="selected", nullable=False)
    selected_priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    selected_topic_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    selected_uncertainty_score: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    selected_frontier_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FrontierLearningEvent(CreatedOnlyMixin, Base):
    __tablename__ = "frontier_learning_events"
    __table_args__ = (
        Index("ix_frontier_learning_events_type_source", "event_type", "source"),
        Index("ix_frontier_learning_events_url_created", "url_id", "created_at"),
        Index("ix_frontier_learning_events_reviewed", "reviewed", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    reviewed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    review_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    topic_frontier_state_id: Mapped[int | None] = mapped_column(ForeignKey("topic_frontier_states.id"), nullable=True)
    frontier_attempt_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_attempts.id"), nullable=True)
    crawl_job_id: Mapped[int | None] = mapped_column(ForeignKey("crawl_jobs.id"), nullable=True)
    scorer_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    policy_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    effective_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    supersedes_event_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_learning_events.id"), nullable=True)
    relates_to_event_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_learning_events.id"), nullable=True)
    before_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    after_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class FrontierStrategyVersion(TimestampMixin, Base):
    __tablename__ = "frontier_strategy_versions"
    __table_args__ = (
        UniqueConstraint("version", name="uq_frontier_strategy_versions_version"),
        Index("ix_frontier_strategy_versions_name_status", "name", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[str] = mapped_column(String(160), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="candidate", nullable=False)
    descriptor_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_event_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_learning_events.id"), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class TopicFrontierState(TimestampMixin, Base):
    __tablename__ = "topic_frontier_states"
    __table_args__ = (
        UniqueConstraint("url_id", name="uq_topic_frontier_states_url"),
        Index("ix_topic_frontier_states_status_priority", "crawl_status", "priority_score"),
        Index("ix_topic_frontier_states_topic_score", "topic_score"),
        Index("ix_topic_frontier_states_duplicate_cluster", "duplicate_cluster_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), nullable=False)
    discovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    discovery_depth: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    discovery_source_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    discovery_source_capture_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    discovery_source_capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    crawl_status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    priority_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    topic_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    uncertainty_score: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    score_breakdown_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    suppression_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    last_selected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    selected_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_render_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_content_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duplicate_cluster_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class TopicPageLabelRecord(CreatedOnlyMixin, Base):
    __tablename__ = "topic_page_labels"

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True, nullable=False)
    label: Mapped[TopicPageLabel] = mapped_column(
        Enum(TopicPageLabel, name="topic_page_label", values_callable=_enum_values), nullable=False
    )
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class TopicLinkEdge(TimestampMixin, Base):
    __tablename__ = "topic_link_edges"
    __table_args__ = (
        UniqueConstraint("source_url_id", "target_url_id", name="uq_topic_link_edges_source_target"),
        Index("ix_topic_link_edges_source", "source_url_id"),
        Index("ix_topic_link_edges_target", "target_url_id"),
        Index("ix_topic_link_edges_target_score", "target_url_id", "max_topic_score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), nullable=False)
    target_url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), nullable=False)
    observation_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    first_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_topic_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_topic_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_scorer_version: Mapped[str | None] = mapped_column(String(120), nullable=True)


class TopicTermCandidate(CreatedOnlyMixin, Base):
    __tablename__ = "topic_term_candidates"

    id: Mapped[int] = mapped_column(primary_key=True)
    term: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[TopicTermApprovalStatus] = mapped_column(
        Enum(TopicTermApprovalStatus, name="topic_term_approval_status", values_callable=_enum_values),
        default=TopicTermApprovalStatus.PENDING,
        nullable=False,
    )


class TopicTermApproval(CreatedOnlyMixin, Base):
    __tablename__ = "topic_term_approvals"

    id: Mapped[int] = mapped_column(primary_key=True)
    candidate_id: Mapped[int] = mapped_column(ForeignKey("topic_term_candidates.id"), index=True, nullable=False)
    status: Mapped[TopicTermApprovalStatus] = mapped_column(
        Enum(TopicTermApprovalStatus, name="topic_term_approval_status", values_callable=_enum_values), nullable=False
    )
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)


class TopicScorerVersion(TimestampMixin, Base):
    __tablename__ = "topic_scorer_versions"
    __table_args__ = (
        UniqueConstraint("version", name="uq_topic_scorer_versions_version"),
        Index("ix_topic_scorer_versions_kind_status", "scorer_kind", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="candidate", nullable=False)
    base_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    scorer_kind: Mapped[str] = mapped_column(String(64), default="rule_weighted_topic_link", nullable=False)
    weights_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    thresholds_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    evaluation_report_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by_event_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_learning_events.id"), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class TopicLearningRun(TimestampMixin, Base):
    __tablename__ = "topic_learning_runs"
    __table_args__ = (
        Index("ix_topic_learning_runs_status_created", "status", "created_at"),
        Index("ix_topic_learning_runs_candidate", "candidate_scorer_version"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(32), default="created", nullable=False)
    base_scorer_version: Mapped[str] = mapped_column(String(120), nullable=False)
    candidate_scorer_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    training_snapshot_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    evaluation_report_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    auto_activation_decision_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_event_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_learning_events.id"), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class CrawlProxy(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "crawl_proxies"

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    proxy_url: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class DomainRoutePackage(CreatedOnlyMixin, Base):
    __tablename__ = "domain_route_packages"
    __table_args__ = (Index("ix_dr_packages_domain_status", "apex_domain_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False)
    folder_id: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RoutePackageTrialRun(TimestampMixin, Base):
    __tablename__ = "route_package_trial_runs"
    __table_args__ = (Index("ix_rp_trial_runs_package_status", "package_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(ForeignKey("domain_route_packages.id"), nullable=False, index=True)
    status: Mapped[RoutePackageTrialStatus] = mapped_column(
        Enum(
            RoutePackageTrialStatus,
            name="route_package_trial_status",
            values_callable=_enum_values,
            validate_strings=True,
        ),
        default=RoutePackageTrialStatus.RUNNING,
        nullable=False,
    )
    schema_name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    artifact_namespace: Mapped[str] = mapped_column(Text, nullable=False)
    max_trial_urls: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    executed_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    successful_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    acceptance_status: Mapped[str] = mapped_column(String(64), default="not_evaluated", nullable=False)
    acceptance_reason: Mapped[str] = mapped_column(String(120), default="no_trial_urls_executed", nullable=False)
    promotion_policy: Mapped[str] = mapped_column(String(32), default="promote_all", nullable=False)
    promoted_schema_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
