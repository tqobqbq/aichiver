from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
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


@dataclass(slots=True)
class FrontierDecisionAudit:
    """Compatibility view for decision evidence embedded in frontier attempts.

    The standalone ``frontier_decision_audits`` table was removed from the final
    schema. Read paths that still need a decision-audit shaped object should
    project it from ``FrontierAttempt.result_json['frontier_decision_audit']``.
    """

    id: int | None = None
    decision_kind: str | None = None
    status: str | None = None
    reason: str | None = None
    selected_url_id: int | None = None
    selected_url: str | None = None
    selected_status: str | None = None
    decision_json: dict | None = None
    counts_json: dict | None = None
    result_json: dict | None = None
    created_at: datetime | None = None


@dataclass(slots=True)
class FrontierLease:
    id: int | None = None
    url_id: int | None = None
    url: str | None = None
    lease_token: str | None = None
    status: str = "claimed"
    expires_at: datetime | None = None
    finished_at: datetime | None = None
    result_json: dict | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class FrontierAttemptColdExportManifest:
    id: int | None = None
    export_key: str | None = None
    partition_key: str | None = None
    status: str | None = None
    attempt_count: int = 0
    min_attempt_id: int | None = None
    max_attempt_id: int | None = None
    min_finished_at: datetime | None = None
    max_finished_at: datetime | None = None
    cutoff_before: datetime | None = None
    source_watermark_finished_at: datetime | None = None
    manifest_digest_prefix: str | None = None
    manifest_json: dict | None = None
    storage_json: dict | None = None
    verification_json: dict | None = None
    deletion_json: dict | None = None
    metadata_json: dict | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class FrontierReadyQueueLagNotification:
    id: int | None = None
    notification_key: str | None = None
    target_key: str | None = None
    notification_kind: str | None = None
    status: str = "pending"
    min_status: str | None = None
    alert_status: str | None = None
    attempt_count: int = 0
    max_attempts: int = 3
    next_attempt_at: datetime | None = None
    claimed_by: str | None = None
    claimed_at: datetime | None = None
    lease_expires_at: datetime | None = None
    payload_json: dict | None = None
    delivery_json: dict | None = None
    last_error_kind: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(slots=True)
class FrontierWorkerLeaseLivenessNotification:
    id: int | None = None
    notification_key: str | None = None
    target_key: str | None = None
    notification_kind: str | None = None
    status: str = "pending"
    min_status: str | None = None
    alert_status: str | None = None
    attempt_count: int = 0
    max_attempts: int = 3
    next_attempt_at: datetime | None = None
    claimed_by: str | None = None
    claimed_at: datetime | None = None
    lease_expires_at: datetime | None = None
    payload_json: dict | None = None
    delivery_json: dict | None = None
    last_error_kind: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class _CompatColumn:
    def __init__(self, name: str) -> None:
        self.name = name
        self.key = name

    def asc(self) -> "_CompatColumn":
        return self

    def desc(self) -> "_CompatColumn":
        return self

    def nullslast(self) -> "_CompatColumn":
        return self

    def _comparison(self, operator_name: str, other: object) -> SimpleNamespace:
        return SimpleNamespace(
            left=self,
            operator=SimpleNamespace(__name__=operator_name),
            right=SimpleNamespace(value=other),
        )

    def in_(self, values: object) -> SimpleNamespace:
        return self._comparison("in", values)

    def __eq__(self, other: object) -> SimpleNamespace:  # type: ignore[override]
        return self._comparison("eq", other)

    def __le__(self, other: object) -> SimpleNamespace:
        return self._comparison("le", other)

    def __ge__(self, other: object) -> SimpleNamespace:
        return self._comparison("ge", other)

    def __lt__(self, other: object) -> SimpleNamespace:
        return self._comparison("lt", other)

    def __gt__(self, other: object) -> SimpleNamespace:
        return self._comparison("gt", other)


class _CompatRowMeta(type):
    def __getattr__(cls, name: str) -> _CompatColumn:
        column = _CompatColumn(name)
        setattr(cls, name, column)
        return column


class _CompatRow(metaclass=_CompatRowMeta):
    _defaults: dict[str, object] = {}
    _columns: tuple[str, ...] = ()

    def __init_subclass__(cls) -> None:
        for name in cls._columns:
            setattr(cls, name, _CompatColumn(name))

    def __init__(self, **kwargs: object) -> None:
        for name, value in self._defaults.items():
            setattr(self, name, value() if callable(value) else value)
        for name in self._columns:
            if name not in self.__dict__:
                setattr(self, name, None)
        for name, value in kwargs.items():
            setattr(self, name, value)

    def __getattr__(self, name: str) -> None:
        if name.startswith("__"):
            raise AttributeError(name)
        return None


class FrontierDecisionAudit(_CompatRow):
    _columns = ("id", "decision_kind", "status", "created_at")
    _defaults = {"decision_json": dict, "counts_json": dict, "result_json": dict}


class FrontierLease(_CompatRow):
    _columns = ("id", "url_id", "url", "lease_token", "status", "expires_at", "created_at")
    _defaults = {"status": "claimed", "result_json": dict}


class FrontierAttemptColdExportManifest(_CompatRow):
    _columns = (
        "id",
        "export_key",
        "partition_key",
        "status",
        "source_watermark_finished_at",
        "created_at",
        "updated_at",
    )
    _defaults = {"attempt_count": 0, "manifest_json": dict, "storage_json": dict, "metadata_json": dict}


class FrontierReadyQueueLagNotification(_CompatRow):
    _columns = ("id", "notification_key", "target_key", "status", "next_attempt_at", "lease_expires_at")
    _defaults = {"status": "pending", "attempt_count": 0, "max_attempts": 3, "payload_json": dict, "delivery_json": dict}


class FrontierWorkerLeaseLivenessNotification(_CompatRow):
    _columns = ("id", "notification_key", "target_key", "status", "next_attempt_at", "lease_expires_at")
    _defaults = {"status": "pending", "attempt_count": 0, "max_attempts": 3, "payload_json": dict, "delivery_json": dict}


for _compat_notification_cls in (FrontierReadyQueueLagNotification, FrontierWorkerLeaseLivenessNotification):
    _compat_notification_cls._defaults = {
        **_compat_notification_cls._defaults,
        "claimed_by": None,
        "claimed_by_hash_prefix": None,
        "claim_token_hash": None,
        "claim_token_hash_prefix": None,
        "claimed_at": None,
        "last_attempt_at": None,
        "last_http_status": None,
        "last_error_kind": None,
        "last_error_message": None,
    }


_COMMON_COMPAT_COLUMNS = (
    "id",
    "status",
    "created_at",
    "updated_at",
    "completed_at",
    "finished_at",
    "requested_at",
    "claimed_at",
    "claim_expires_at",
    "lease_expires_at",
    "next_attempt_at",
    "run_key",
    "queue_key",
    "request_key",
    "trial_key",
    "approval_key",
    "proposal_key",
    "patch_artifact_key",
    "notification_key",
    "target_key",
    "recommendation_key",
    "price_version_key",
    "reconciliation_key",
    "invoice_line_key",
    "rule_key",
    "allocation_key",
    "manifest_key",
    "verification_key",
    "worker_group",
    "provider",
    "storage_backend",
    "storage_class",
    "region",
    "request_status",
    "automation_kind",
    "automation_status",
    "deployment_status",
    "review_status",
    "schedule_status",
    "reconciliation_status",
    "invoice_line_kind",
    "cost_scope_kind",
    "rule_status",
    "site_crawler_id",
    "generated_run_id",
    "payload_id",
    "artifact_id",
    "capture_id",
    "capture_kind",
    "url_id",
    "script_id",
    "band_index",
    "band_hash",
    "plan_id",
    "work_item_id",
    "queue_status",
    "claimed_by",
    "claim_token_hash",
    "claim_token_hash_prefix",
)

_COMMON_COMPAT_DEFAULTS = {
    "status": "pending",
    "request_status": "pending",
    "attempt_count": 0,
    "claim_count": 0,
    "max_attempts": 3,
    "payload_json": dict,
    "request_json": dict,
    "result_json": dict,
    "metadata_json": dict,
    "report_json": dict,
    "manifest_json": dict,
    "evaluation_json": dict,
    "deployment_json": dict,
    "billing_json": dict,
    "cost_json": dict,
    "approval_json": dict,
    "delivery_json": dict,
}


class _DeletedTableCompatRow(_CompatRow):
    _columns = _COMMON_COMPAT_COLUMNS
    _defaults = _COMMON_COMPAT_DEFAULTS


class PreservationEventLog(_DeletedTableCompatRow):
    pass


class GeneratedAiBudgetApproval(_DeletedTableCompatRow):
    pass


class GeneratedAiProviderBillingReconciliation(_DeletedTableCompatRow):
    pass


class GeneratedAiCallQuotaLedger(_DeletedTableCompatRow):
    pass


class GeneratedAiProviderPriceVersion(_DeletedTableCompatRow):
    pass


class GeneratedLearningSampleLabel(_DeletedTableCompatRow):
    pass


class GeneratedLearningSnapshotExportResult(_DeletedTableCompatRow):
    pass


class GeneratedLearningSnapshotExportWorkItem(_DeletedTableCompatRow):
    pass


class GeneratedLearningSnapshotManifest(_DeletedTableCompatRow):
    pass


class GeneratedPromptModelOfflineReplayResult(_DeletedTableCompatRow):
    pass


class GeneratedPromptModelOfflineReplayWorkItem(_DeletedTableCompatRow):
    pass


class GeneratedPromptModelRolloutDecision(_DeletedTableCompatRow):
    pass


class GeneratedScriptRunBenchmark(_DeletedTableCompatRow):
    pass


class GeneratedScriptRunPrompt(_DeletedTableCompatRow):
    pass


class GeneratedScriptBenchmarkDataset(_DeletedTableCompatRow):
    pass


class GeneratedScriptBenchmarkUrl(_DeletedTableCompatRow):
    pass


class GeneratedSiteCrawlerPayloadQualityAlertNotification(_DeletedTableCompatRow):
    pass


class GeneratedSiteCrawlerPayloadLshBand(_DeletedTableCompatRow):
    pass


class GeneratedSiteCrawlerPayloadSimilarityVerification(_DeletedTableCompatRow):
    pass


class GeneratedSiteCrawlerSelectorMaterializationRequest(_DeletedTableCompatRow):
    pass


class GeneratedSiteCrawlerSelectorPatchArtifact(_DeletedTableCompatRow):
    pass


class GeneratedSiteCrawlerSelectorRepairApproval(_DeletedTableCompatRow):
    pass


class GeneratedSiteCrawlerSelectorRepairTrial(_DeletedTableCompatRow):
    pass


class GeneratedSiteCrawlerSelectorUpdateProposal(_DeletedTableCompatRow):
    pass


class SearchIndexAlertNotification(_DeletedTableCompatRow):
    pass


class SearchIndexWorkerFleetRecommendation(_DeletedTableCompatRow):
    pass


class SearchIndexWorkerFleetTarget(_DeletedTableCompatRow):
    pass


class ArtifactStorageDeletionApproval(_DeletedTableCompatRow):
    pass


class ArtifactStorageBillingReconciliation(_DeletedTableCompatRow):
    pass


class ArtifactStorageCostAllocation(_DeletedTableCompatRow):
    pass


class ArtifactStorageCostAllocationRule(_DeletedTableCompatRow):
    pass


class ArtifactStorageFixityResult(_DeletedTableCompatRow):
    pass


class ArtifactStorageFixityWorkItem(_DeletedTableCompatRow):
    pass


class ArtifactStorageInventoryManifestRun(_DeletedTableCompatRow):
    pass


class ArtifactStorageInvoiceLineSummary(_DeletedTableCompatRow):
    pass


class ArtifactStoragePriceVersion(_DeletedTableCompatRow):
    pass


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
    latest_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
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
    generated_run_id: Mapped[int] = mapped_column(Integer, nullable=False)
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
            name="uq_gscpewl_worker",
        ),
        Index(
            "ix_gscpewl_status_expires",
            "status",
            "expires_at",
        ),
        Index(
            "ix_gscpewl_group_status_expires",
            "worker_group",
            "status",
            "expires_at",
        ),
        Index(
            "ix_gscpewl_worker_hash_status",
            "worker_id_hash_prefix",
            "status",
        ),
        Index(
            "ix_gscpewl_generation_status_expires",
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
    frontier_lease_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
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
    frontier_lease_id: Mapped[int] = mapped_column(Integer, nullable=False)
    frontier_attempt_id: Mapped[int] = mapped_column(ForeignKey("frontier_attempts.id"), nullable=False)
    url_id: Mapped[int] = mapped_column(ForeignKey("urls.id"), nullable=False)
    attempt_status: Mapped[str] = mapped_column(String(64), nullable=False)
    commit_status: Mapped[str] = mapped_column(String(32), default="committed", nullable=False)
    lease_token_hash_prefix: Mapped[str | None] = mapped_column(String(16), nullable=True)
    committed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    commit_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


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
