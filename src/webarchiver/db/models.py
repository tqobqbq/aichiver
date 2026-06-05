from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB as PostgreSQLJSONB
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import (
    CaptureStatus,
    DdlMode,
    RoutePackageTrialStatus,
    ScriptStatus,
    TopicPageLabel,
    TopicTermStatus,
    TriggerType,
)
from webarchiver.db.session import Base

JSONB = JSON().with_variant(PostgreSQLJSONB(), "postgresql")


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
    route_script_id: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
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
    artifact_processor_script_id: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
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
    artifact_processor_script_id: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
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


class FrontierAttempt(TimestampMixin, Base):
    __tablename__ = "frontier_attempts"
    __table_args__ = (
        Index("ix_frontier_attempts_url_created", "url_id", "created_at"),
        Index("ix_frontier_attempts_status", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True, nullable=False)
    topic_frontier_state_id: Mapped[int | None] = mapped_column(
        ForeignKey("topic_frontier_states.id"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(String(64), default="selected", nullable=False)
    result_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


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


class TopicTermCandidate(CreatedOnlyMixin, Base):
    __tablename__ = "topic_term_candidates"

    id: Mapped[int] = mapped_column(primary_key=True)
    term: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[TopicTermStatus] = mapped_column(
        Enum(TopicTermStatus, name="topic_term_status", values_callable=_enum_values),
        default=TopicTermStatus.PENDING,
        nullable=False,
    )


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
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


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
    executed_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    successful_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_url_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    acceptance_status: Mapped[str] = mapped_column(String(64), default="not_evaluated", nullable=False)
    acceptance_reason: Mapped[str] = mapped_column(String(120), default="no_trial_urls_executed", nullable=False)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SiteAiPackage(TimestampMixin, Base):
    __tablename__ = "site_ai_packages"
    __table_args__ = (
        Index("ix_site_ai_packages_apex_status", "apex_domain_id", "status"),
        Index("ix_site_ai_packages_script", "script_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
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
    next_review_milestone: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    review_checkpoint_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class SiteAiTrialRun(TimestampMixin, Base):
    __tablename__ = "site_ai_trial_runs"
    __table_args__ = (Index("ix_site_ai_trial_runs_package_status", "site_package_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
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
        UniqueConstraint(
            "site_package_id",
            "stage",
            "staging_run_id",
            "record_key",
            "is_deleted",
            name="uq_site_ai_record_stage_key",
        ),
        Index("ix_site_ai_records_apex_stage_url", "apex_domain_id", "stage", "source_url"),
        Index("ix_site_ai_records_package_stage", "site_package_id", "stage"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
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


# --- Fetch-escalation / anti-bot pipeline (g5) --------------------------------
# All per-apex; apex count << URL count, so one row per apex is cheap. No new
# per-URL tables — per-attempt state stays in FrontierAttempt.result_json.


class ProxyEndpoint(TimestampMixin, SoftDeleteMixin, Base):
    """A proxy the crawler may route through. ``proxy_url`` is a secret and must
    never be logged or surfaced in evidence payloads."""

    __tablename__ = "proxy_endpoints"
    __table_args__ = (UniqueConstraint("proxy_url", name="uq_proxy_endpoints_url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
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
    """Sticky, learned per-apex fetch state: a shared cookie jar, the proxy this
    apex is pinned to, the authentication state, the minimum capture tier we have
    learned this apex needs, and coarse challenge/render flags."""

    __tablename__ = "apex_sessions"
    __table_args__ = (UniqueConstraint("apex_domain_id", name="uq_apex_sessions_apex"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), index=True, nullable=False)
    # Playwright storage_state shape {"cookies": [...], "origins": [...]} so that
    # httpx and Playwright read/write the same jar.
    cookies_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    sticky_proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxy_endpoints.id"), nullable=True)
    auth_state: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    tier_floor: Mapped[str] = mapped_column(String(24), default="requests", nullable=False)
    flags_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    cookies_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ApexCredential(TimestampMixin, SoftDeleteMixin, Base):
    """Per-apex login credentials. ``username_enc``/``secret_enc`` hold Fernet
    ciphertext; plaintext credentials are never stored or logged."""

    __tablename__ = "apex_credentials"
    __table_args__ = (UniqueConstraint("apex_domain_id", "is_deleted", name="uq_apex_credentials_apex"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), index=True, nullable=False)
    login_url: Mapped[str] = mapped_column(Text, nullable=False)
    login_kind: Mapped[str] = mapped_column(String(16), default="form_post", nullable=False)
    username_field: Mapped[str | None] = mapped_column(String(120), nullable=True)
    password_field: Mapped[str | None] = mapped_column(String(120), nullable=True)
    extra_fields_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    username_enc: Mapped[str] = mapped_column(Text, nullable=False)
    secret_enc: Mapped[str] = mapped_column(Text, nullable=False)
    success_markers_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class PendingHumanChallenge(TimestampMixin, Base):
    """A capture parked for a human to solve in a browser. The companion
    extension claims it, a person clears the challenge, and the resulting cookies
    are posted back to resume the crawl."""

    __tablename__ = "pending_human_challenges"
    __table_args__ = (
        Index("ix_pending_human_status_created", "status", "created_at"),
        Index("ix_pending_human_apex", "apex_domain_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True, nullable=False)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), index=True, nullable=False)
    challenge_kind: Mapped[str] = mapped_column(String(24), default="unknown", nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    claim_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    detail_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    solved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
