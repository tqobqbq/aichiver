from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Float,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    desc,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import (
    BrowserSessionStatus,
    CaptureStatus,
    DdlMode,
    RoutePackageBlockedUrlStatus,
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


class GeneratedScriptRun(CreatedOnlyMixin, Base):
    __tablename__ = "generated_script_runs"
    __table_args__ = (Index("ix_generated_script_runs_script_stage", "script_id", "pipeline_stage"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    pipeline_stage: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(64), default="generated", nullable=False)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    wire_api: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acceptance_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acceptance_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    samples_json: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    sample_summaries_json: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    profile_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    generation_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    evaluation_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    registration_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    lineage_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedScriptRunBenchmark(CreatedOnlyMixin, Base):
    __tablename__ = "generated_script_run_benchmarks"
    __table_args__ = (Index("ix_generated_script_run_benchmarks_run", "run_id", "trial_index"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("generated_script_runs.id"), index=True, nullable=False)
    trial_index: Mapped[int] = mapped_column(Integer, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    success: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    capture_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedScriptRunPrompt(CreatedOnlyMixin, Base):
    __tablename__ = "generated_script_run_prompts"
    __table_args__ = (Index("ix_generated_script_run_prompts_run_stage", "run_id", "stage"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("generated_script_runs.id"), index=True, nullable=False)
    stage: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_key: Mapped[str] = mapped_column(String(160), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    schema_name: Mapped[str] = mapped_column(String(160), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    response_schema_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedLearningSampleLabel(CreatedOnlyMixin, Base):
    __tablename__ = "generated_learning_sample_labels"
    __table_args__ = (
        UniqueConstraint("label_key", name="uq_generated_learning_sample_labels_key"),
        Index(
            "ix_generated_learning_sample_labels_sample_created",
            "sample_key_hash_prefix",
            "created_at",
        ),
        Index(
            "ix_generated_learning_sample_labels_kind_value_created",
            "label_kind",
            "label_value",
            "created_at",
        ),
        Index(
            "ix_generated_learning_sample_labels_split_status_created",
            "split",
            "label_status",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    label_key: Mapped[str] = mapped_column(String(160), nullable=False)
    sample_key_hash_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    script_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    evidence_schema_version: Mapped[str] = mapped_column(String(96), nullable=False)
    split: Mapped[str] = mapped_column(String(32), nullable=False)
    label_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    label_value: Mapped[str] = mapped_column(String(64), nullable=False)
    label_status: Mapped[str] = mapped_column(String(32), default="recorded", nullable=False)
    confidence_bucket: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source: Mapped[str] = mapped_column(String(120), nullable=False)
    reviewer_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    label_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedLearningSnapshotManifest(CreatedOnlyMixin, Base):
    __tablename__ = "generated_learning_snapshot_manifests"
    __table_args__ = (
        UniqueConstraint("manifest_run_key", name="uq_generated_learning_snapshot_manifests_key"),
        Index(
            "ix_generated_learning_snapshot_manifests_snapshot_window",
            "snapshot_id",
            "export_window",
            "shard_id",
        ),
        Index(
            "ix_generated_learning_snapshot_manifests_status_created",
            "manifest_status",
            "created_at",
        ),
        Index(
            "ix_generated_learning_snapshot_manifests_digest_created",
            "manifest_digest_prefix",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    manifest_run_key: Mapped[str] = mapped_column(String(160), nullable=False)
    snapshot_id: Mapped[str] = mapped_column(String(96), nullable=False)
    export_window: Mapped[str] = mapped_column(String(64), nullable=False)
    shard_id: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_schema_version: Mapped[str] = mapped_column(String(96), nullable=False)
    producer_version: Mapped[str] = mapped_column(String(96), nullable=False)
    manifest_status: Mapped[str] = mapped_column(String(32), default="recorded", nullable=False)
    source_run_watermark: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    source_label_watermark: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    training_row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    holdout_row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    labeled_holdout_row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    byte_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    manifest_digest_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    content_digest_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    input_profile_digest_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    manifest_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedLearningSnapshotExportWorkItem(CreatedOnlyMixin, Base):
    __tablename__ = "generated_learning_snapshot_export_work_items"
    __table_args__ = (
        UniqueConstraint("work_item_key", name="uq_generated_learning_snapshot_export_work_items_key"),
        Index(
            "ix_generated_learning_snapshot_export_work_items_status_priority",
            "export_status",
            "priority_score",
            "created_at",
        ),
        Index(
            "ix_generated_learning_snapshot_export_work_items_snapshot_status",
            "snapshot_id",
            "export_window",
            "export_status",
            "created_at",
        ),
        Index(
            "ix_generated_learning_snapshot_export_work_items_manifest_digest",
            "manifest_digest_prefix",
            "created_at",
        ),
        Index(
            "ix_generated_learning_snapshot_export_work_items_claim_expiry",
            "export_status",
            "claim_expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    work_item_key: Mapped[str] = mapped_column(String(160), nullable=False)
    manifest_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    snapshot_id: Mapped[str] = mapped_column(String(96), nullable=False)
    export_window: Mapped[str] = mapped_column(String(64), nullable=False)
    shard_id: Mapped[int] = mapped_column(Integer, nullable=False)
    export_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    export_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    priority_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    evidence_schema_version: Mapped[str] = mapped_column(String(96), nullable=False)
    producer_version: Mapped[str] = mapped_column(String(96), nullable=False)
    manifest_run_key_hash_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    manifest_digest_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    content_digest_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source_run_watermark: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    source_label_watermark: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    training_row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    holdout_row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    labeled_holdout_row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    byte_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    claim_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_token_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    work_item_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedLearningSnapshotExportResult(CreatedOnlyMixin, Base):
    __tablename__ = "generated_learning_snapshot_export_results"
    __table_args__ = (
        UniqueConstraint("result_key", name="uq_generated_learning_snapshot_export_results_key"),
        Index(
            "ix_generated_learning_snapshot_export_results_snapshot_created",
            "snapshot_id",
            "export_window",
            "export_kind",
            "created_at",
        ),
        Index(
            "ix_generated_learning_snapshot_export_results_status_created",
            "result_status",
            "created_at",
        ),
        Index(
            "ix_generated_learning_snapshot_export_results_digest_created",
            "artifact_digest_prefix",
            "created_at",
        ),
        Index(
            "ix_generated_learning_snapshot_export_results_storage_key_hash",
            "artifact_storage_key_hash_prefix",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    result_key: Mapped[str] = mapped_column(String(160), nullable=False)
    work_item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    work_item_key_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    snapshot_id: Mapped[str] = mapped_column(String(96), nullable=False)
    export_window: Mapped[str] = mapped_column(String(64), nullable=False)
    shard_id: Mapped[int] = mapped_column(Integer, nullable=False)
    export_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    result_status: Mapped[str] = mapped_column(String(32), nullable=False)
    row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    training_row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    holdout_row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    labeled_holdout_row_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    byte_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    evidence_source: Mapped[str] = mapped_column(String(120), nullable=False)
    artifact_digest_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    artifact_storage_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    artifact_storage_key_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    artifact_size_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    artifact_content_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    manifest_digest_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    worker_id_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    claim_token_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedAiCallQuotaLedger(CreatedOnlyMixin, Base):
    __tablename__ = "generated_ai_call_quota_ledger"
    __table_args__ = (
        UniqueConstraint("quota_entry_key", name="uq_generated_ai_call_quota_ledger_entry_key"),
        Index("ix_generated_ai_call_quota_ledger_run_stage", "run_id", "stage"),
        Index("ix_generated_ai_call_quota_ledger_created", "created_at"),
        Index("ix_generated_ai_call_quota_ledger_model_created", "model", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    quota_entry_key: Mapped[str] = mapped_column(String(160), nullable=False)
    run_id: Mapped[int] = mapped_column(ForeignKey("generated_script_runs.id"), index=True, nullable=False)
    stage: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_schema_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cache_hit: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    provider_call_skipped: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ledger_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedAiProviderPriceVersion(CreatedOnlyMixin, Base):
    __tablename__ = "generated_ai_provider_price_versions"
    __table_args__ = (
        UniqueConstraint("price_version_key", name="uq_generated_ai_provider_price_versions_key"),
        Index(
            "ix_generated_ai_provider_price_versions_provider_model",
            "provider",
            "model",
            "status",
            "effective_from",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    price_version_key: Mapped[str] = mapped_column(String(160), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    price_version: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    input_token_price_per_million: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    output_token_price_per_million: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    price_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedAiProviderBillingReconciliation(CreatedOnlyMixin, Base):
    __tablename__ = "generated_ai_provider_billing_reconciliations"
    __table_args__ = (
        UniqueConstraint(
            "reconciliation_key",
            name="uq_generated_ai_provider_billing_reconciliations_key",
        ),
        Index(
            "ix_generated_ai_provider_billing_reconciliations_provider_period",
            "provider",
            "billing_period_start",
            "billing_period_end",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    reconciliation_key: Mapped[str] = mapped_column(String(160), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    billing_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    billing_period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    provider_billed_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ledger_estimated_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    cost_delta: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    cost_delta_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    ledger_entry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    priced_ledger_entry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    missing_price_entry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ledger_truncated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    reconciliation_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reconciliation_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedAiBudgetApproval(CreatedOnlyMixin, Base):
    __tablename__ = "generated_ai_budget_approvals"
    __table_args__ = (
        UniqueConstraint("approval_key", name="uq_generated_ai_budget_approvals_key"),
        Index(
            "ix_generated_ai_budget_approvals_scope_status_period",
            "budget_scope",
            "approval_status",
            "budget_period_start",
            "budget_period_end",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    approval_key: Mapped[str] = mapped_column(String(160), nullable=False)
    budget_scope: Mapped[str] = mapped_column(String(80), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    budget_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    budget_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    token_budget: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cost_budget: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    approval_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    requested_by_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    approved_by_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    approval_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedPromptModelRolloutDecision(CreatedOnlyMixin, Base):
    __tablename__ = "generated_prompt_model_rollout_decisions"
    __table_args__ = (
        UniqueConstraint("decision_key", name="uq_generated_prompt_model_rollout_decisions_key"),
        Index(
            "ix_generated_prompt_model_rollout_decisions_prompt_status",
            "prompt_key",
            "prompt_schema_name",
            "model",
            "decision_status",
            "created_at",
        ),
        Index(
            "ix_generated_prompt_model_rollout_decisions_decision_created",
            "decision",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    decision_key: Mapped[str] = mapped_column(String(160), nullable=False)
    prompt_key: Mapped[str] = mapped_column(String(160), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_schema_name: Mapped[str] = mapped_column(String(160), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    decision_status: Mapped[str] = mapped_column(String(32), default="recorded", nullable=False)
    target_prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence_source: Mapped[str] = mapped_column(String(120), nullable=False)
    evidence_window_run_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    benchmark_pass_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    accepted_run_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    needs_review_run_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rejected_run_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_repair_attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    decision_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    decided_by_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    decision_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedPromptModelOfflineReplayWorkItem(CreatedOnlyMixin, Base):
    __tablename__ = "generated_prompt_model_offline_replay_work_items"
    __table_args__ = (
        UniqueConstraint("work_item_key", name="uq_generated_prompt_model_offline_replay_work_items_key"),
        Index(
            "ix_generated_prompt_model_offline_replay_work_items_status_priority",
            "replay_status",
            "priority_score",
            "created_at",
        ),
        Index(
            "ix_generated_prompt_model_offline_replay_work_items_prompt_status",
            "prompt_key",
            "prompt_schema_name",
            "model",
            "replay_status",
            "created_at",
        ),
        Index(
            "ix_generated_prompt_model_offline_replay_work_items_claims",
            "replay_status",
            "claim_expires_at",
            "priority_score",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    work_item_key: Mapped[str] = mapped_column(String(160), nullable=False)
    prompt_key: Mapped[str] = mapped_column(String(160), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_schema_name: Mapped[str] = mapped_column(String(160), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    replay_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    replay_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    priority_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    target_prompt_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    evidence_source: Mapped[str] = mapped_column(String(120), nullable=False)
    trigger_reason_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    holdout_sample_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    candidate_run_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    claim_token_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    claim_token_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    work_item_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedPromptModelOfflineReplayResult(CreatedOnlyMixin, Base):
    __tablename__ = "generated_prompt_model_offline_replay_results"
    __table_args__ = (
        UniqueConstraint("result_key", name="uq_generated_prompt_model_offline_replay_results_key"),
        Index(
            "ix_generated_prompt_model_offline_replay_results_prompt_created",
            "prompt_key",
            "prompt_schema_name",
            "model",
            "created_at",
        ),
        Index(
            "ix_generated_prompt_model_offline_replay_results_status_created",
            "result_status",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    result_key: Mapped[str] = mapped_column(String(160), nullable=False)
    work_item_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    work_item_key_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    prompt_key: Mapped[str] = mapped_column(String(160), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    prompt_schema_name: Mapped[str] = mapped_column(String(160), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    replay_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    result_status: Mapped[str] = mapped_column(String(32), nullable=False)
    replayed_sample_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    passed_sample_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_sample_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    score_pass_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    evidence_source: Mapped[str] = mapped_column(String(120), nullable=False)
    artifact_digest_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    worker_id_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    claim_token_hash_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedCrawlerAutomationRequest(Base):
    __tablename__ = "generated_crawler_automation_requests"
    __table_args__ = (
        UniqueConstraint("run_key", name="uq_generated_crawler_automation_requests_run_key"),
        Index(
            "ix_generated_crawler_automation_requests_kind_status",
            "automation_kind",
            "request_status",
            "requested_at",
        ),
        Index(
            "ix_generated_crawler_automation_requests_kind_auto_req",
            "automation_kind",
            "automation_status",
            "request_status",
            "requested_at",
        ),
        Index(
            "ix_generated_crawler_automation_requests_status_requested",
            "request_status",
            "requested_at",
        ),
        Index(
            "ix_generated_crawler_automation_requests_status_claim_expires",
            "request_status",
            "claim_expires_at",
        ),
        Index(
            "ix_generated_crawler_automation_requests_worker_status_expires",
            "claimed_by_worker",
            "request_status",
            "claim_expires_at",
        ),
        Index(
            "ix_generated_crawler_automation_requests_status_completed",
            "request_status",
            "completed_at",
        ),
        Index(
            "ix_generated_crawler_automation_requests_site_schedule_cursor",
            "automation_kind",
            "automation_status",
            "request_status",
            "schedule_cursor_processed_at",
            "completed_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_key: Mapped[str] = mapped_column(String(255), nullable=False)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True, nullable=False)
    latest_run_id: Mapped[int | None] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=True)
    automation_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    automation_status: Mapped[str] = mapped_column(String(64), nullable=False)
    deployment_status: Mapped[str] = mapped_column(String(64), nullable=False)
    trigger: Mapped[str] = mapped_column(String(120), nullable=False)
    request_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    request_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    claimed_by_worker: Mapped[str | None] = mapped_column(String(120), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claim_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_token_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    claim_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    claim_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completion_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    completion_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    schedule_cursor_processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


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
    latest_run_id: Mapped[int | None] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=True)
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
    generated_run_id: Mapped[int] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=False)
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


class GeneratedSiteCrawlerPayloadLshBand(CreatedOnlyMixin, Base):
    __tablename__ = "generated_site_crawler_payload_lsh_bands"
    __table_args__ = (
        UniqueConstraint(
            "payload_id",
            "band_index",
            name="uq_generated_site_crawler_payload_lsh_bands_payload_band",
        ),
        Index(
            "ix_generated_site_crawler_payload_lsh_bands_band",
            "band_index",
            "band_hash",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_payload_lsh_bands_crawler_band",
            "site_crawler_id",
            "band_index",
            "band_hash",
        ),
        Index("ix_generated_site_crawler_payload_lsh_bands_payload", "payload_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    payload_id: Mapped[int] = mapped_column(ForeignKey("generated_site_crawler_payloads.id"), nullable=False)
    site_crawler_id: Mapped[int] = mapped_column(ForeignKey("generated_site_crawlers.id"), nullable=False)
    generated_run_id: Mapped[int] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=False)
    content_signature: Mapped[str] = mapped_column(String(71), nullable=False)
    band_index: Mapped[int] = mapped_column(Integer, nullable=False)
    band_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    shingle_count: Mapped[int] = mapped_column(Integer, nullable=False)
    minhash_permutation_count: Mapped[int] = mapped_column(Integer, nullable=False)
    lsh_band_count: Mapped[int] = mapped_column(Integer, nullable=False)
    signature_digest_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    band_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class GeneratedSiteCrawlerPayloadSimilarityVerification(CreatedOnlyMixin, Base):
    __tablename__ = "generated_site_crawler_payload_similarity_verifications"
    __table_args__ = (
        UniqueConstraint(
            "verification_key",
            name="uq_generated_site_crawler_payload_similarity_verifications_key",
        ),
        Index(
            "ix_generated_site_crawler_payload_similarity_verifications_payload",
            "payload_id",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_payload_similarity_verifications_candidate",
            "candidate_payload_id",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_payload_similarity_verifications_status",
            "verification_status",
            "similarity_bucket",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    verification_key: Mapped[str] = mapped_column(String(160), nullable=False)
    payload_id: Mapped[int] = mapped_column(ForeignKey("generated_site_crawler_payloads.id"), nullable=False)
    candidate_payload_id: Mapped[int] = mapped_column(
        ForeignKey("generated_site_crawler_payloads.id"),
        nullable=False,
    )
    site_crawler_id: Mapped[int | None] = mapped_column(ForeignKey("generated_site_crawlers.id"), nullable=True)
    candidate_site_crawler_id: Mapped[int | None] = mapped_column(
        ForeignKey("generated_site_crawlers.id"),
        nullable=True,
    )
    source_profile: Mapped[str] = mapped_column(String(120), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(64), nullable=False)
    similarity_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    similarity_bucket: Mapped[str] = mapped_column(String(32), nullable=False)
    shared_lsh_band_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lsh_band_overlap_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    max_payload_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_read_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class GeneratedSiteCrawlerSelectorRepairTrial(CreatedOnlyMixin, Base):
    __tablename__ = "generated_site_crawler_selector_repair_trials"
    __table_args__ = (
        UniqueConstraint("trial_key", name="uq_generated_site_crawler_selector_repair_trials_key"),
        Index(
            "ix_generated_site_crawler_selector_repair_trials_request",
            "request_id",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_selector_repair_trials_crawler_status",
            "site_crawler_id",
            "trial_status",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_selector_repair_trials_field_selector",
            "field_name_hash_prefix",
            "selector_hash_prefix",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    trial_key: Mapped[str] = mapped_column(String(160), nullable=False)
    request_id: Mapped[int] = mapped_column(ForeignKey("generated_crawler_automation_requests.id"), nullable=False)
    site_crawler_id: Mapped[int | None] = mapped_column(ForeignKey("generated_site_crawlers.id"), nullable=True)
    generated_run_id: Mapped[int | None] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=True)
    script_id: Mapped[int | None] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=True)
    source_profile: Mapped[str] = mapped_column(String(160), nullable=False)
    trial_status: Mapped[str] = mapped_column(String(64), nullable=False)
    field_name_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    selector_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    candidate_strategy: Mapped[str | None] = mapped_column(String(96), nullable=True)
    candidate_success_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    sampled_source_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    source_artifact_read_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    source_bytes_read: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_source_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    max_candidate_selectors: Mapped[int] = mapped_column(Integer, nullable=False)
    min_candidate_success_rate: Mapped[float] = mapped_column(Float, nullable=False)
    evidence_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class GeneratedSiteCrawlerSelectorRepairApproval(CreatedOnlyMixin, Base):
    __tablename__ = "generated_site_crawler_selector_repair_approvals"
    __table_args__ = (
        UniqueConstraint("approval_key", name="uq_generated_site_crawler_selector_repair_approvals_key"),
        Index(
            "ix_generated_site_crawler_selector_repair_approvals_trial",
            "trial_id",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_selector_repair_approvals_crawler_status",
            "site_crawler_id",
            "approval_status",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_selector_repair_approvals_field_selector",
            "field_name_hash_prefix",
            "selector_hash_prefix",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    approval_key: Mapped[str] = mapped_column(String(160), nullable=False)
    trial_id: Mapped[int] = mapped_column(ForeignKey("generated_site_crawler_selector_repair_trials.id"), nullable=False)
    request_id: Mapped[int] = mapped_column(ForeignKey("generated_crawler_automation_requests.id"), nullable=False)
    site_crawler_id: Mapped[int | None] = mapped_column(ForeignKey("generated_site_crawlers.id"), nullable=True)
    generated_run_id: Mapped[int | None] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=True)
    script_id: Mapped[int | None] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=True)
    reviewer_id_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    approval_status: Mapped[str] = mapped_column(String(64), nullable=False)
    field_name_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    selector_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    candidate_success_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_candidate_success_rate: Mapped[float] = mapped_column(Float, nullable=False)
    evidence_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class GeneratedSiteCrawlerSelectorUpdateProposal(CreatedOnlyMixin, Base):
    __tablename__ = "generated_site_crawler_selector_update_proposals"
    __table_args__ = (
        UniqueConstraint("proposal_key", name="uq_generated_site_crawler_selector_update_proposals_key"),
        Index(
            "ix_generated_site_crawler_selector_update_proposals_approval",
            "approval_id",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_selector_update_proposals_crawler_status",
            "site_crawler_id",
            "proposal_status",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_selector_update_proposals_field_selector",
            "field_name_hash_prefix",
            "selector_hash_prefix",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    proposal_key: Mapped[str] = mapped_column(String(160), nullable=False)
    approval_id: Mapped[int] = mapped_column(
        ForeignKey("generated_site_crawler_selector_repair_approvals.id"),
        nullable=False,
    )
    trial_id: Mapped[int] = mapped_column(ForeignKey("generated_site_crawler_selector_repair_trials.id"), nullable=False)
    request_id: Mapped[int] = mapped_column(ForeignKey("generated_crawler_automation_requests.id"), nullable=False)
    site_crawler_id: Mapped[int | None] = mapped_column(ForeignKey("generated_site_crawlers.id"), nullable=True)
    generated_run_id: Mapped[int | None] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=True)
    script_id: Mapped[int | None] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=True)
    proposal_status: Mapped[str] = mapped_column(String(64), nullable=False)
    field_name_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    selector_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    candidate_strategy: Mapped[str | None] = mapped_column(String(96), nullable=True)
    candidate_success_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_candidate_success_rate: Mapped[float] = mapped_column(Float, nullable=False)
    proposal_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class GeneratedSiteCrawlerSelectorMaterializationRequest(CreatedOnlyMixin, Base):
    __tablename__ = "generated_site_crawler_selector_materialization_requests"
    __table_args__ = (
        UniqueConstraint("request_key", name="uq_generated_site_crawler_selector_materialization_requests_key"),
        Index(
            "ix_generated_site_crawler_selector_materialization_requests_proposal",
            "proposal_id",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_selector_materialization_requests_ready",
            "materialization_status",
            "next_attempt_at",
            "id",
        ),
        Index(
            "ix_generated_site_crawler_selector_materialization_requests_crawler_status",
            "site_crawler_id",
            "materialization_status",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    request_key: Mapped[str] = mapped_column(String(160), nullable=False)
    proposal_id: Mapped[int] = mapped_column(
        ForeignKey("generated_site_crawler_selector_update_proposals.id"),
        nullable=False,
    )
    approval_id: Mapped[int] = mapped_column(
        ForeignKey("generated_site_crawler_selector_repair_approvals.id"),
        nullable=False,
    )
    trial_id: Mapped[int] = mapped_column(ForeignKey("generated_site_crawler_selector_repair_trials.id"), nullable=False)
    request_id: Mapped[int] = mapped_column(ForeignKey("generated_crawler_automation_requests.id"), nullable=False)
    site_crawler_id: Mapped[int | None] = mapped_column(ForeignKey("generated_site_crawlers.id"), nullable=True)
    generated_run_id: Mapped[int | None] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=True)
    script_id: Mapped[int | None] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=True)
    materialization_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    materialization_status: Mapped[str] = mapped_column(String(64), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    field_name_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    selector_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    request_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class GeneratedSiteCrawlerSelectorPatchArtifact(CreatedOnlyMixin, Base):
    __tablename__ = "generated_site_crawler_selector_patch_artifacts"
    __table_args__ = (
        UniqueConstraint("patch_artifact_key", name="uq_generated_site_crawler_selector_patch_artifacts_key"),
        Index(
            "ix_generated_site_crawler_selector_patch_artifacts_request",
            "materialization_request_id",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_selector_patch_artifacts_crawler_status",
            "site_crawler_id",
            "patch_status",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_selector_patch_artifacts_field_selector",
            "field_name_hash_prefix",
            "selector_hash_prefix",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    patch_artifact_key: Mapped[str] = mapped_column(String(160), nullable=False)
    materialization_request_id: Mapped[int] = mapped_column(
        ForeignKey("generated_site_crawler_selector_materialization_requests.id"),
        nullable=False,
    )
    proposal_id: Mapped[int] = mapped_column(
        ForeignKey("generated_site_crawler_selector_update_proposals.id"),
        nullable=False,
    )
    approval_id: Mapped[int] = mapped_column(
        ForeignKey("generated_site_crawler_selector_repair_approvals.id"),
        nullable=False,
    )
    trial_id: Mapped[int] = mapped_column(ForeignKey("generated_site_crawler_selector_repair_trials.id"), nullable=False)
    request_id: Mapped[int] = mapped_column(ForeignKey("generated_crawler_automation_requests.id"), nullable=False)
    site_crawler_id: Mapped[int | None] = mapped_column(ForeignKey("generated_site_crawlers.id"), nullable=True)
    generated_run_id: Mapped[int | None] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=True)
    script_id: Mapped[int | None] = mapped_column(ForeignKey("crawler_scripts.id"), nullable=True)
    patch_status: Mapped[str] = mapped_column(String(64), nullable=False)
    materialization_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    patch_storage_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    patch_digest: Mapped[str] = mapped_column(String(160), nullable=False)
    patch_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    patch_content_type: Mapped[str] = mapped_column(String(120), nullable=False)
    patch_schema_version: Mapped[str] = mapped_column(String(96), nullable=False)
    field_name_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    selector_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    patch_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    verification_status: Mapped[str] = mapped_column(String(64), default="unverified", nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    application_status: Mapped[str] = mapped_column(String(64), default="not_applied", nullable=False)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    application_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    post_apply_trial_status: Mapped[str] = mapped_column(String(64), default="not_trialed", nullable=False)
    post_apply_trialed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    post_apply_trial_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    post_apply_source_trial_status: Mapped[str] = mapped_column(String(64), default="not_trialed", nullable=False)
    post_apply_source_trialed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    post_apply_source_trial_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    post_apply_live_trial_status: Mapped[str] = mapped_column(String(64), default="not_trialed", nullable=False)
    post_apply_live_trialed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    post_apply_live_trial_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    promotion_status: Mapped[str] = mapped_column(String(64), default="not_reviewed", nullable=False)
    promotion_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    promotion_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    rollback_status: Mapped[str] = mapped_column(String(64), default="not_rolled_back", nullable=False)
    rolled_back_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rollback_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedSiteCrawlerPayloadExtractionWorkItem(TimestampMixin, Base):
    __tablename__ = "generated_site_crawler_payload_extraction_work_items"
    __table_args__ = (
        UniqueConstraint("queue_key", name="uq_generated_site_crawler_payload_extraction_work_items_key"),
        Index(
            "ix_generated_site_crawler_payload_extraction_work_items_ready",
            "status",
            "next_attempt_at",
            "id",
        ),
        Index(
            "ix_generated_site_crawler_payload_extraction_work_items_crawler",
            "site_crawler_id",
            "status",
            "next_attempt_at",
        ),
        Index(
            "ix_generated_site_crawler_payload_extraction_work_items_capture",
            "source_capture_kind",
            "source_capture_id",
            "status",
        ),
        Index(
            "ix_generated_site_crawler_payload_extraction_work_items_claim",
            "claim_token_hash",
            "lease_expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    queue_key: Mapped[str] = mapped_column(String(160), nullable=False)
    site_crawler_id: Mapped[int] = mapped_column(ForeignKey("generated_site_crawlers.id"), nullable=False)
    generated_run_id: Mapped[int] = mapped_column(ForeignKey("generated_script_runs.id"), nullable=False)
    attempt_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_attempts.id"), nullable=True)
    crawl_job_id: Mapped[int | None] = mapped_column(ForeignKey("crawl_jobs.id"), nullable=True)
    url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    source_capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_capture_id: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    claim_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_result_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    work_item_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class GeneratedSiteCrawlerPayloadExtractionWorkerLease(TimestampMixin, Base):
    __tablename__ = "generated_site_crawler_payload_extraction_worker_leases"
    __table_args__ = (
        UniqueConstraint(
            "worker_group",
            "worker_id",
            name="uq_generated_site_crawler_payload_extraction_worker_leases_worker",
        ),
        Index(
            "ix_generated_site_crawler_payload_extraction_worker_leases_status_expires",
            "status",
            "expires_at",
        ),
        Index(
            "ix_generated_site_crawler_payload_extraction_worker_leases_group_status_expires",
            "worker_group",
            "status",
            "expires_at",
        ),
        Index(
            "ix_generated_site_crawler_payload_extraction_worker_leases_worker_hash_status",
            "worker_id_hash_prefix",
            "status",
        ),
        Index(
            "ix_generated_site_crawler_payload_extraction_worker_leases_generation_status_expires",
            "worker_id",
            "lease_generation",
            "status",
            "expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    worker_id: Mapped[str] = mapped_column(String(255), nullable=False)
    worker_id_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    worker_group: Mapped[str] = mapped_column(String(96), nullable=False)
    lease_generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    renewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    heartbeat_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    transition_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    worker_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class GeneratedScriptBenchmarkDataset(CreatedOnlyMixin, Base):
    __tablename__ = "generated_script_benchmark_datasets"
    __table_args__ = (UniqueConstraint("name", name="uq_generated_script_benchmark_datasets_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    apex_domain: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(64), default="manual", nullable=False)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedScriptBenchmarkUrl(CreatedOnlyMixin, Base):
    __tablename__ = "generated_script_benchmark_urls"
    __table_args__ = (Index("ix_generated_script_benchmark_urls_dataset", "dataset_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    dataset_id: Mapped[int] = mapped_column(
        ForeignKey("generated_script_benchmark_datasets.id"),
        index=True,
        nullable=False,
    )
    url: Mapped[str] = mapped_column(Text, nullable=False)
    expected_capture_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GetArtifact(CreatedOnlyMixin, SoftDeleteMixin, Base):
    __tablename__ = "get_artifacts"
    __table_args__ = (Index("ix_get_artifacts_size_hash", "size_bytes", "content_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    storage_path: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    payload_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload_storage_backend: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_hash_algorithm: Mapped[str | None] = mapped_column(String(32), nullable=True)


class PostArtifact(CreatedOnlyMixin, SoftDeleteMixin, Base):
    __tablename__ = "post_artifacts"
    __table_args__ = (Index("ix_post_artifacts_size_hash", "size_bytes", "content_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    storage_path: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    payload_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload_storage_backend: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_hash_algorithm: Mapped[str | None] = mapped_column(String(32), nullable=True)


class ArtifactStorageDeletionApproval(CreatedOnlyMixin, Base):
    __tablename__ = "artifact_storage_deletion_approvals"
    __table_args__ = (
        Index("ix_artifact_storage_deletion_approvals_plan", "plan_id", "created_at"),
        Index("ix_artifact_storage_deletion_approvals_decision_created", "decision", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[str] = mapped_column(String(96), nullable=False)
    plan_digest: Mapped[str] = mapped_column(String(71), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    approved_by: Mapped[str] = mapped_column(String(255), nullable=False)
    approval_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    candidate_delete_count: Mapped[int] = mapped_column(Integer, nullable=False)
    blocked_referenced_count: Mapped[int] = mapped_column(Integer, nullable=False)
    blocked_retention_count: Mapped[int] = mapped_column(Integer, nullable=False)
    minimum_age_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    plan_fingerprint_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class ArtifactStoragePriceVersion(CreatedOnlyMixin, Base):
    __tablename__ = "artifact_storage_price_versions"
    __table_args__ = (
        UniqueConstraint("price_version_key", name="uq_artifact_storage_price_versions_key"),
        Index(
            "ix_artifact_storage_price_versions_provider_backend",
            "provider",
            "storage_backend",
            "storage_class",
            "region",
            "status",
            "effective_from",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    price_version_key: Mapped[str] = mapped_column(String(160), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_backend: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_class: Mapped[str] = mapped_column(String(64), nullable=False)
    region: Mapped[str | None] = mapped_column(String(64), nullable=True)
    price_version: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    storage_price_usd_per_gib_month: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    request_price_usd_per_million_operations: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    inventory_scan_price_usd_per_million_objects: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    fixity_read_price_usd_per_gib: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    price_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ArtifactStorageBillingReconciliation(CreatedOnlyMixin, Base):
    __tablename__ = "artifact_storage_billing_reconciliations"
    __table_args__ = (
        UniqueConstraint("reconciliation_key", name="uq_artifact_storage_billing_reconciliations_key"),
        Index(
            "ix_artifact_storage_billing_reconciliations_provider_period",
            "provider",
            "billing_period_start",
            "billing_period_end",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    reconciliation_key: Mapped[str] = mapped_column(String(160), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_backend: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_class: Mapped[str] = mapped_column(String(64), nullable=False)
    region: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    billing_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    billing_period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    provider_billed_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    ledger_estimated_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    cost_delta: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    cost_delta_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    price_version_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    missing_price_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    observed_storage_bytes_total: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    observed_request_operation_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    observed_inventory_scan_object_count: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    observed_fixity_read_bytes_total: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    reconciliation_status: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reconciliation_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ArtifactStorageInvoiceLineSummary(CreatedOnlyMixin, Base):
    __tablename__ = "artifact_storage_invoice_line_summaries"
    __table_args__ = (
        UniqueConstraint("invoice_line_key", name="uq_artifact_storage_invoice_line_summaries_key"),
        Index(
            "ix_artifact_storage_invoice_line_summaries_provider_period",
            "provider",
            "billing_period_start",
            "billing_period_end",
        ),
        Index(
            "ix_artifact_storage_invoice_line_summaries_source",
            "invoice_source_hash_prefix",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_line_key: Mapped[str] = mapped_column(String(160), nullable=False)
    invoice_source_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    invoice_line_identifier_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_backend: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_class: Mapped[str] = mapped_column(String(64), nullable=False)
    region: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    billing_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    billing_period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    invoice_line_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    usage_unit: Mapped[str] = mapped_column(String(64), nullable=False)
    usage_quantity: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    billed_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    line_status: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    invoice_line_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ArtifactStorageCostAllocation(CreatedOnlyMixin, Base):
    __tablename__ = "artifact_storage_cost_allocations"
    __table_args__ = (
        UniqueConstraint("allocation_key", name="uq_artifact_storage_cost_allocations_key"),
        Index(
            "ix_artifact_storage_cost_allocations_scope_period",
            "cost_scope_kind",
            "cost_scope_hash_prefix",
            "billing_period_start",
            "billing_period_end",
        ),
        Index("ix_artifact_storage_cost_allocations_reconciliation", "reconciliation_key_hash_prefix", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    allocation_key: Mapped[str] = mapped_column(String(160), nullable=False)
    reconciliation_key_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_backend: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_class: Mapped[str] = mapped_column(String(64), nullable=False)
    region: Mapped[str | None] = mapped_column(String(64), nullable=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD", nullable=False)
    billing_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    billing_period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cost_scope_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    cost_scope_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    allocation_basis: Mapped[str] = mapped_column(String(64), nullable=False)
    allocation_ratio: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    allocated_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    source_cost: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    allocation_status: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    allocation_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ArtifactStorageCostAllocationRule(CreatedOnlyMixin, Base):
    __tablename__ = "artifact_storage_cost_allocation_rules"
    __table_args__ = (
        UniqueConstraint("rule_key", name="uq_artifact_storage_cost_allocation_rules_key"),
        Index(
            "ix_artifact_storage_cost_allocation_rules_scope_status",
            "cost_scope_kind",
            "rule_status",
            "effective_from",
        ),
        Index("ix_artifact_storage_cost_allocation_rules_provider_status", "provider", "rule_status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    rule_key: Mapped[str] = mapped_column(String(160), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cost_scope_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    cost_scope_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    allocation_basis: Mapped[str] = mapped_column(String(64), nullable=False)
    allocation_ratio: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rule_status: Mapped[str] = mapped_column(String(32), nullable=False)
    source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    rule_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ArtifactStorageFixityResult(CreatedOnlyMixin, Base):
    __tablename__ = "artifact_storage_fixity_results"
    __table_args__ = (
        Index("ix_artifact_storage_fixity_results_run", "run_id", "id"),
        Index("ix_artifact_storage_fixity_results_status_created", "verification_status", "created_at"),
        Index("ix_artifact_storage_fixity_results_artifact", "artifact_kind", "artifact_id", "created_at"),
        Index("ix_artifact_storage_fixity_results_digest", "expected_digest_prefix", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(96), nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sample_day: Mapped[str | None] = mapped_column(String(10), nullable=True)
    artifact_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    artifact_id: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_digest_prefix: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actual_digest_prefix: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_content_length_bucket: Mapped[str | None] = mapped_column(String(32), nullable=True)
    actual_content_length_bucket: Mapped[str | None] = mapped_column(String(32), nullable=True)
    content_type_bucket: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False)
    error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    bytes_read: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    result_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class ArtifactStorageFixityWorkItem(TimestampMixin, Base):
    __tablename__ = "artifact_storage_fixity_work_items"
    __table_args__ = (
        UniqueConstraint("queue_key", name="uq_artifact_storage_fixity_work_items_queue_key"),
        Index("ix_artifact_storage_fixity_work_items_ready", "status", "next_attempt_at", "id"),
        Index("ix_artifact_storage_fixity_work_items_artifact", "artifact_kind", "artifact_id", "status"),
        Index("ix_artifact_storage_fixity_work_items_digest", "expected_digest_prefix", "sample_day"),
        Index("ix_artifact_storage_fixity_work_items_claim", "claim_token_hash", "lease_expires_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    queue_key: Mapped[str] = mapped_column(String(96), nullable=False)
    enqueue_run_id: Mapped[str] = mapped_column(String(96), nullable=False)
    enqueue_worker_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_profile: Mapped[str] = mapped_column(String(96), nullable=False)
    sample_day: Mapped[str | None] = mapped_column(String(10), nullable=True)
    artifact_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    artifact_id: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_digest_prefix: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expected_content_length_bucket: Mapped[str | None] = mapped_column(String(32), nullable=True)
    content_type_bucket: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sample_score_bucket: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    claim_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_result_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    work_item_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class ArtifactStorageInventoryManifestRun(CreatedOnlyMixin, Base):
    __tablename__ = "artifact_storage_inventory_manifest_runs"
    __table_args__ = (
        UniqueConstraint("manifest_run_key", name="uq_artifact_storage_inventory_manifest_runs_key"),
        Index("ix_artifact_storage_inventory_manifest_runs_run", "run_id", "id"),
        Index("ix_artifact_storage_inventory_manifest_runs_manifest", "manifest_key_hash", "created_at"),
        Index("ix_artifact_storage_inventory_manifest_runs_cursor", "inventory_cursor", "created_at"),
        Index("ix_artifact_storage_inventory_manifest_runs_status_created", "ingest_status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    manifest_run_key: Mapped[str] = mapped_column(String(96), nullable=False)
    run_id: Mapped[str] = mapped_column(String(96), nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    inventory_cursor: Mapped[str] = mapped_column(String(96), nullable=False)
    manifest_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_key_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    manifest_format: Mapped[str] = mapped_column(String(16), nullable=False)
    prefix_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    complete_manifest: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ingest_status: Mapped[str] = mapped_column(String(32), nullable=False)
    manifest_bytes_read: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    manifest_row_scan_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    inventory_object_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    active_reference_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    referenced_inventory_key_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    orphan_candidate_key_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    missing_reference_key_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    manifest_summary_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class PreservationEventLog(CreatedOnlyMixin, Base):
    __tablename__ = "preservation_event_log"
    __table_args__ = (
        UniqueConstraint("event_key", name="uq_preservation_event_log_event_key"),
        Index("ix_preservation_event_log_day_type", "event_day", "event_type", "id"),
        Index("ix_preservation_event_log_object", "object_identifier_hash", "created_at"),
        Index("ix_preservation_event_log_capture", "related_capture_kind", "related_capture_id", "created_at"),
        Index("ix_preservation_event_log_artifact", "artifact_kind", "artifact_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    event_key: Mapped[str] = mapped_column(String(96), nullable=False)
    preservation_event_id: Mapped[str] = mapped_column(String(96), nullable=False)
    event_day: Mapped[str] = mapped_column(String(10), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    event_outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    event_detail_bucket: Mapped[str | None] = mapped_column(String(64), nullable=True)
    object_identifier_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    object_identifier_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    object_digest_prefix: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_digest_prefix: Mapped[str | None] = mapped_column(String(64), nullable=True)
    object_size_bucket: Mapped[str | None] = mapped_column(String(32), nullable=True)
    linking_agent_identifier_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    linking_object_identifier_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    related_capture_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    related_capture_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    artifact_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    artifact_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    event_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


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
    artifact_id: Mapped[int | None] = mapped_column(ForeignKey("get_artifacts.id"), nullable=True)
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
    response_headers_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_credential_id: Mapped[int | None] = mapped_column(ForeignKey("session_credentials.id"), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PendingNetworkResponse(CreatedOnlyMixin, Base):
    __tablename__ = "pending_network_responses"
    __table_args__ = (
        Index("ix_pending_network_responses_url_used", "url_id", "used_at"),
        Index("ix_pending_network_responses_created", "created_at"),
        Index("ix_pending_network_responses_body_digest", "body_digest"),
        Index("ix_pending_network_responses_body_storage_path", "body_storage_backend", "body_storage_path"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True, nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    method_code: Mapped[int] = mapped_column(ForeignKey("request_method_codes.id"), index=True, nullable=False)
    source_capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_capture_id: Mapped[int] = mapped_column(Integer, nullable=False)
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    content_type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    headers_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    body_bytes: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    body_storage_backend: Mapped[str | None] = mapped_column(String(64), nullable=True)
    body_storage_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    body_digest: Mapped[str | None] = mapped_column(String(71), nullable=True)
    body_compression_codec: Mapped[str | None] = mapped_column(String(32), nullable=True)
    body_uncompressed_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    body_compressed_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    body_storage_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PostCapture(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "post_captures"

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True)
    script_id: Mapped[int] = mapped_column(ForeignKey("crawler_scripts.id"), index=True)
    request_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("post_artifacts.id"), nullable=True)
    response_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("get_artifacts.id"), nullable=True)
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
    response_headers_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    session_credential_id: Mapped[int | None] = mapped_column(ForeignKey("session_credentials.id"), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CaptureSearchDocument(TimestampMixin, Base):
    __tablename__ = "capture_search_documents"
    __table_args__ = (
        UniqueConstraint("capture_kind", "capture_id", name="uq_capture_search_documents_capture"),
        Index("ix_capture_search_documents_url", "url_id"),
        Index("ix_capture_search_documents_captured_at", "captured_at"),
        Index("ix_capture_search_documents_search_vector", "search_vector", postgresql_using="gin"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    capture_id: Mapped[int] = mapped_column(Integer, nullable=False)
    url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    final_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    original_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    document: Mapped[str] = mapped_column(Text, nullable=False)
    indexed_fields_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    search_vector = Column(TSVECTOR, nullable=True)


class SearchIndexWorkItem(TimestampMixin, Base):
    __tablename__ = "search_index_work_items"
    __table_args__ = (
        UniqueConstraint("queue_key", name="uq_search_index_work_items_queue_key"),
        Index("ix_search_index_work_items_ready", "status", "next_attempt_at", "id"),
        Index("ix_search_index_work_items_capture", "capture_kind", "capture_id", "status"),
        Index("ix_search_index_work_items_claim", "claimed_by", "lease_expires_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    queue_key: Mapped[str] = mapped_column(String(96), nullable=False)
    capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    capture_id: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_result_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    work_item_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class SearchIndexAlertNotification(TimestampMixin, Base):
    __tablename__ = "search_index_alert_notifications"
    __table_args__ = (
        UniqueConstraint("notification_key", name="uq_search_index_alert_notifications_key"),
        Index("ix_search_index_alert_notifications_ready", "status", "next_attempt_at", "id"),
        Index("ix_search_index_alert_notifications_target", "target_key", "status", "next_attempt_at"),
        Index("ix_search_index_alert_notifications_status_created", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    notification_key: Mapped[str] = mapped_column(String(96), nullable=False)
    target_key: Mapped[str] = mapped_column(String(96), nullable=False)
    target_url_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    notification_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    min_status: Mapped[str] = mapped_column(String(16), nullable=False)
    alert_status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    delivery_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class GeneratedSiteCrawlerPayloadQualityAlertNotification(TimestampMixin, Base):
    __tablename__ = "generated_site_crawler_payload_quality_alert_notifications"
    __table_args__ = (
        UniqueConstraint("notification_key", name="uq_generated_site_crawler_payload_quality_alert_notifications_key"),
        Index(
            "ix_generated_site_crawler_payload_quality_alert_notifications_ready",
            "status",
            "next_attempt_at",
            "id",
        ),
        Index(
            "ix_generated_site_crawler_payload_quality_alert_notifications_target",
            "target_key",
            "status",
            "next_attempt_at",
        ),
        Index(
            "ix_generated_site_crawler_payload_quality_alert_notifications_status_created",
            "status",
            "created_at",
        ),
        Index(
            "ix_generated_site_crawler_payload_quality_alert_notifications_claim",
            "claimed_by_hash_prefix",
            "lease_expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    notification_key: Mapped[str] = mapped_column(String(96), nullable=False)
    target_key: Mapped[str] = mapped_column(String(96), nullable=False)
    target_endpoint_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    notification_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    min_status: Mapped[str] = mapped_column(String(16), nullable=False)
    alert_status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    claimed_by_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    claim_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_token_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    delivery_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class FrontierReadyQueueLagNotification(TimestampMixin, Base):
    __tablename__ = "frontier_ready_queue_lag_notifications"
    __table_args__ = (
        UniqueConstraint("notification_key", name="uq_frontier_ready_queue_lag_notifications_key"),
        Index("ix_frontier_ready_queue_lag_notifications_ready", "status", "next_attempt_at", "id"),
        Index("ix_frontier_ready_queue_lag_notifications_target", "target_key", "status", "next_attempt_at"),
        Index("ix_frontier_ready_queue_lag_notifications_status_created", "status", "created_at"),
        Index("ix_frontier_ready_queue_lag_notifications_claim", "claimed_by_hash_prefix", "lease_expires_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    notification_key: Mapped[str] = mapped_column(String(96), nullable=False)
    target_key: Mapped[str] = mapped_column(String(96), nullable=False)
    notification_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    min_status: Mapped[str] = mapped_column(String(16), nullable=False)
    alert_status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    claimed_by_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    claim_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_token_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    delivery_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class FrontierWorkerLeaseLivenessNotification(TimestampMixin, Base):
    __tablename__ = "frontier_worker_lease_liveness_notifications"
    __table_args__ = (
        UniqueConstraint("notification_key", name="uq_frontier_worker_lease_liveness_notifications_key"),
        Index("ix_frontier_worker_lease_liveness_notifications_ready", "status", "next_attempt_at", "id"),
        Index("ix_frontier_worker_lease_liveness_notifications_target", "target_key", "status", "next_attempt_at"),
        Index("ix_frontier_worker_lease_liveness_notifications_status_created", "status", "created_at"),
        Index(
            "ix_frontier_worker_lease_liveness_notifications_claim",
            "claimed_by_hash_prefix",
            "lease_expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    notification_key: Mapped[str] = mapped_column(String(96), nullable=False)
    target_key: Mapped[str] = mapped_column(String(96), nullable=False)
    notification_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    min_status: Mapped[str] = mapped_column(String(16), nullable=False)
    alert_status: Mapped[str] = mapped_column(String(16), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    claimed_by_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    claim_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_token_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    delivery_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class SearchIndexWorkerLease(TimestampMixin, Base):
    __tablename__ = "search_index_worker_leases"
    __table_args__ = (
        UniqueConstraint("worker_group", "worker_id", name="uq_search_index_worker_leases_worker"),
        Index("ix_search_index_worker_leases_status_expires", "status", "expires_at"),
        Index("ix_search_index_worker_leases_group_status_expires", "worker_group", "status", "expires_at"),
        Index("ix_search_index_worker_leases_worker_hash_status", "worker_id_hash_prefix", "status"),
        Index(
            "ix_search_index_worker_leases_worker_generation_status_expires",
            "worker_id",
            "lease_generation",
            "status",
            "expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    worker_id: Mapped[str] = mapped_column(String(255), nullable=False)
    worker_id_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    worker_group: Mapped[str] = mapped_column(String(96), nullable=False)
    lease_generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    renewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    heartbeat_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    transition_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    worker_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class SearchIndexWorkerFleetRecommendation(TimestampMixin, Base):
    __tablename__ = "search_index_worker_fleet_recommendations"
    __table_args__ = (
        UniqueConstraint("recommendation_key", name="uq_search_index_worker_fleet_recommendations_key"),
        Index(
            "ix_search_index_worker_fleet_recommendations_group_created",
            "worker_group",
            "created_at",
        ),
        Index(
            "ix_search_index_worker_fleet_recommendations_status_created",
            "status",
            "created_at",
        ),
        Index(
            "ix_search_index_worker_fleet_recommendations_action_created",
            "recommended_action",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    recommendation_key: Mapped[str] = mapped_column(String(96), nullable=False)
    worker_group: Mapped[str] = mapped_column(String(96), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="recorded", nullable=False)
    readiness_status: Mapped[str] = mapped_column(String(16), nullable=False)
    recommended_action: Mapped[str] = mapped_column(String(96), nullable=False)
    recommended_worker_count: Mapped[int] = mapped_column(Integer, nullable=False)
    healthy_worker_count: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_gap_count: Mapped[int] = mapped_column(Integer, nullable=False)
    ready_backlog_count: Mapped[int] = mapped_column(Integer, nullable=False)
    observed_workload_count: Mapped[int] = mapped_column(Integer, nullable=False)
    target_ready_backlog_per_worker: Mapped[int] = mapped_column(Integer, nullable=False)
    max_recommended_worker_count: Mapped[int] = mapped_column(Integer, nullable=False)
    recommendation_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class SearchIndexWorkerFleetTarget(TimestampMixin, Base):
    __tablename__ = "search_index_worker_fleet_targets"
    __table_args__ = (
        UniqueConstraint("target_key", name="uq_search_index_worker_fleet_targets_key"),
        Index(
            "ix_search_index_worker_fleet_targets_group_created",
            "worker_group",
            "created_at",
        ),
        Index(
            "ix_search_index_worker_fleet_targets_status_created",
            "status",
            "created_at",
        ),
        Index(
            "ix_search_index_worker_fleet_targets_action_created",
            "orchestration_action",
            "created_at",
        ),
        Index(
            "ix_search_index_worker_fleet_targets_claim_expires",
            "status",
            "claim_expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    target_key: Mapped[str] = mapped_column(String(96), nullable=False)
    worker_group: Mapped[str] = mapped_column(String(96), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    orchestration_action: Mapped[str] = mapped_column(String(64), nullable=False)
    desired_worker_count: Mapped[int] = mapped_column(Integer, nullable=False)
    current_worker_count: Mapped[int] = mapped_column(Integer, nullable=False)
    min_worker_count: Mapped[int] = mapped_column(Integer, nullable=False)
    max_worker_count: Mapped[int] = mapped_column(Integer, nullable=False)
    source_recommendation_id: Mapped[int | None] = mapped_column(
        ForeignKey("search_index_worker_fleet_recommendations.id"), nullable=True
    )
    source_recommendation_key_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    recommended_action: Mapped[str] = mapped_column(String(96), nullable=False)
    recommended_worker_count: Mapped[int] = mapped_column(Integer, nullable=False)
    healthy_worker_count: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_gap_count: Mapped[int] = mapped_column(Integer, nullable=False)
    ready_backlog_count: Mapped[int] = mapped_column(Integer, nullable=False)
    orchestrator_id_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    orchestrator_id_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    claim_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    claim_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    target_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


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


class CapturePayloadDigestIndex(TimestampMixin, Base):
    __tablename__ = "capture_payload_digest_index"
    __table_args__ = (
        UniqueConstraint("capture_kind", "capture_id", name="uq_capture_payload_digest_index_capture"),
        Index(
            "ix_capture_payload_digest_index_lookup",
            "digest_prefix",
            "payload_digest",
            "content_length",
            "captured_at",
            "capture_kind",
            "capture_id",
        ),
        Index("ix_capture_payload_digest_index_shard", "shard_id", "digest_prefix", "captured_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    payload_digest: Mapped[str] = mapped_column(String(71), nullable=False)
    digest_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    shard_id: Mapped[int] = mapped_column(Integer, nullable=False)
    content_length: Mapped[int] = mapped_column(Integer, nullable=False)
    content_length_bucket_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content_type_code: Mapped[int | None] = mapped_column(ForeignKey("content_type_codes.id"), nullable=True)
    capture_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    capture_id: Mapped[int] = mapped_column(Integer, nullable=False)
    artifact_id: Mapped[int] = mapped_column(ForeignKey("get_artifacts.id"), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FrontierDecisionAudit(CreatedOnlyMixin, Base):
    __tablename__ = "frontier_decision_audits"
    __table_args__ = (
        Index("ix_frontier_decision_audits_created", "created_at"),
        Index("ix_frontier_decision_audits_selected_url", "selected_url_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    decision_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    selected_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    selected_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    selected_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decision_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    counts_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class FrontierLease(CreatedOnlyMixin, Base):
    __tablename__ = "frontier_leases"
    __table_args__ = (
        Index("ix_frontier_leases_url_status", "url_id", "status"),
        Index("ix_frontier_leases_status_expires", "status", "expires_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    lease_token: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(String(32), default="claimed", nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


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
    frontier_lease_id: Mapped[int | None] = mapped_column(ForeignKey("frontier_leases.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(64), default="selected", nullable=False)
    selected_priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    selected_topic_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    selected_uncertainty_score: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    selected_frontier_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    host_budget_snapshot_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    result_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_kind: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FrontierResultCommit(TimestampMixin, Base):
    __tablename__ = "frontier_result_commits"
    __table_args__ = (
        UniqueConstraint("commit_key", name="uq_frontier_result_commits_commit_key"),
        Index(
            "ix_frontier_result_commits_lease_attempt_url_status",
            "frontier_lease_id",
            "frontier_attempt_id",
            "url_id",
            "commit_status",
        ),
        Index("ix_frontier_result_commits_status_created", "commit_status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    commit_key: Mapped[str] = mapped_column(String(255), nullable=False)
    frontier_lease_id: Mapped[int] = mapped_column(ForeignKey("frontier_leases.id"), nullable=False)
    frontier_attempt_id: Mapped[int] = mapped_column(ForeignKey("frontier_attempts.id"), nullable=False)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), nullable=False)
    attempt_status: Mapped[str] = mapped_column(String(64), nullable=False)
    commit_status: Mapped[str] = mapped_column(String(32), default="committed", nullable=False)
    lease_token_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    commit_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class FrontierAttemptColdExportManifest(TimestampMixin, Base):
    __tablename__ = "frontier_attempt_cold_export_manifests"
    __table_args__ = (
        UniqueConstraint("export_key", name="uq_frontier_attempt_cold_export_manifests_export_key"),
        Index("ix_frontier_attempt_cold_export_manifests_status_created", "status", "created_at"),
        Index(
            "ix_frontier_attempt_cold_export_manifests_partition_watermark",
            "partition_key",
            "source_watermark_finished_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    export_key: Mapped[str] = mapped_column(String(160), nullable=False)
    partition_key: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="manifest_recorded", nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False)
    min_attempt_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_attempt_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    min_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    max_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cutoff_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_watermark_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    manifest_digest_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    manifest_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class HostBudgetState(TimestampMixin, Base):
    __tablename__ = "host_budget_states"
    __table_args__ = (
        UniqueConstraint("apex_domain_id", name="uq_host_budget_states_apex_domain"),
        Index("ix_host_budget_states_status_cooldown", "status", "cooldown_until"),
        Index("ix_host_budget_states_host_key", "host_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False)
    host_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recent_success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    recent_failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    crawl_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    in_flight_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    allowed_concurrency: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    rolling_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rolling_yield_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    adaptive_delay_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_policy_update_source: Mapped[str | None] = mapped_column(String(120), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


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
    host_budget_state_id: Mapped[int | None] = mapped_column(ForeignKey("host_budget_states.id"), nullable=True)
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
        Index("ix_topic_frontier_states_retry_after", "retry_after"),
        Index("ix_topic_frontier_states_revisit_after", "revisit_after"),
        Index(
            "ix_topic_frontier_states_status_next_eligible_priority",
            "crawl_status",
            "next_eligible_at",
            "priority_score",
        ),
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
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revisit_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_eligible_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_selected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    selected_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_render_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_content_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    duplicate_cluster_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class FrontierReadyQueue(TimestampMixin, Base):
    __tablename__ = "frontier_ready_queue"
    __table_args__ = (
        UniqueConstraint("url_id", name="uq_frontier_ready_queue_url"),
        Index(
            "ix_frontier_ready_queue_ready_claim",
            "shard_id",
            "ready_bucket",
            "ready_at",
            "priority_desc",
            "url_id",
        ),
        Index(
            "ix_frontier_ready_queue_topic_claim_ordering",
            "shard_id",
            "ready_bucket",
            desc("topic_score_bucket"),
            desc("branch_yield_score"),
            "ready_at",
            "priority_desc",
            "url_id",
        ),
        Index(
            "ix_frontier_ready_queue_global_topic_claim_ordering",
            "ready_bucket",
            desc("topic_score_bucket"),
            desc("branch_yield_score"),
            "ready_at",
            "priority_desc",
            "shard_id",
            "url_id",
        ),
        Index("ix_frontier_ready_queue_state", "crawl_status", "ready_at"),
        Index("ix_frontier_ready_queue_apex", "apex_domain_id", "ready_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), nullable=False)
    topic_frontier_state_id: Mapped[int | None] = mapped_column(ForeignKey("topic_frontier_states.id"), nullable=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False)
    full_domain_id: Mapped[int] = mapped_column(ForeignKey("full_domains.id"), nullable=False)
    shard_id: Mapped[int] = mapped_column(Integer, nullable=False)
    ready_bucket: Mapped[int] = mapped_column(Integer, nullable=False)
    ready_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    priority_desc: Mapped[int] = mapped_column(Integer, nullable=False)
    priority_score: Mapped[int] = mapped_column(Integer, nullable=False)
    topic_score_bucket: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    branch_yield_score: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    crawl_status: Mapped[str] = mapped_column(String(32), nullable=False)
    eligible_by_domain: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    suppression_hint: Mapped[str | None] = mapped_column(String(120), nullable=True)
    should_render: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    canonical_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    host_hash_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    row_key_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class FrontierWorkerLease(TimestampMixin, Base):
    __tablename__ = "frontier_worker_leases"
    __table_args__ = (
        UniqueConstraint("shard_id", name="uq_frontier_worker_leases_shard"),
        Index("ix_frontier_worker_leases_status_expires", "status", "expires_at"),
        Index("ix_frontier_worker_leases_worker", "worker_id", "status"),
        Index(
            "ix_frontier_worker_leases_worker_generation_status_expires",
            "worker_id",
            "lease_generation",
            "status",
            "expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    worker_id: Mapped[str] = mapped_column(String(160), nullable=False)
    shard_id: Mapped[int] = mapped_column(Integer, nullable=False)
    host_partition_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    lease_generation: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    renewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    heartbeat_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    transition_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    worker_set_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class TopicPageLabelRecord(CreatedOnlyMixin, Base):
    __tablename__ = "topic_page_labels"

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), index=True, nullable=False)
    label: Mapped[TopicPageLabel] = mapped_column(
        Enum(TopicPageLabel, name="topic_page_label", values_callable=_enum_values), nullable=False
    )
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class TopicLinkObservation(CreatedOnlyMixin, Base):
    __tablename__ = "topic_link_observations"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), index=True, nullable=True)
    target_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), index=True, nullable=True)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    target_url: Mapped[str] = mapped_column(Text, nullable=False)
    anchor_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    surrounding_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    dom_region: Mapped[str | None] = mapped_column(String(32), nullable=True)
    score_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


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


class TopicTrainingExample(CreatedOnlyMixin, Base):
    __tablename__ = "topic_training_examples"

    id: Mapped[int] = mapped_column(primary_key=True)
    url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), index=True, nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    label: Mapped[str] = mapped_column(String(32), nullable=False)
    features_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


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


class BranchYieldMetric(TimestampMixin, Base):
    __tablename__ = "branch_yield_metrics"
    __table_args__ = (
        UniqueConstraint("scope_type", "scope_key", "scorer_version", name="uq_branch_yield_metrics_scope_version"),
        Index("ix_branch_yield_metrics_scope", "scope_type", "scope_key"),
        Index("ix_branch_yield_metrics_yield", "yield_score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    scope_type: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(512), nullable=False)
    source_url_id: Mapped[int | None] = mapped_column(ForeignKey("urls.id"), nullable=True)
    host_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    path_signature: Mapped[str | None] = mapped_column(String(255), nullable=True)
    selected_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    strong_label_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    weak_label_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    irrelevant_label_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    average_topic_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    yield_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scorer_version: Mapped[str] = mapped_column(String(120), default="topic-link-rule-v1", nullable=False)
    metadata_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class BrowserSession(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "browser_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    plugin_client_id: Mapped[str] = mapped_column(String(255), index=True)
    status: Mapped[BrowserSessionStatus] = mapped_column(
        Enum(BrowserSessionStatus, name="browser_session_status", values_callable=_enum_values),
        default=BrowserSessionStatus.ACTIVE,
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


class RoutePackageBlockedUrl(CreatedOnlyMixin, Base):
    __tablename__ = "route_package_blocked_urls"
    __table_args__ = (Index("ix_rp_blocked_urls_package_status", "package_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    package_id: Mapped[int] = mapped_column(ForeignKey("domain_route_packages.id"), nullable=False, index=True)
    trial_run_id: Mapped[int | None] = mapped_column(ForeignKey("route_package_trial_runs.id"), nullable=True, index=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[RoutePackageBlockedUrlStatus] = mapped_column(
        Enum(
            RoutePackageBlockedUrlStatus,
            name="route_package_blocked_url_status",
            values_callable=_enum_values,
            validate_strings=True,
        ),
        default=RoutePackageBlockedUrlStatus.BLOCKED_TRIAL_QUOTA,
        nullable=False,
    )
    blocked_reason: Mapped[str] = mapped_column(String(120), default="trial_quota_exhausted", nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
