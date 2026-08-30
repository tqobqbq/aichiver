from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import DOUBLE_PRECISION, JSONB
from sqlalchemy.dialects.postgresql import UUID as PostgreSQLUUID
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import (
    GetUrlErrorKind,
    TopicPageLabel,
    TopicTermStatus,
)
from aichiver.db.models.base import (
    Base,
    PROJECT_SECOND_NOW_SQL,
    ProjectSecond,
    SignedInt16,
    SignedInt16Enum,
    SignedInt32,
    SignedInt64,
)
from aichiver.db.sequence_policy import HIGH_THROUGHPUT_SEQUENCE_CACHE


class GetUrl(Base):
    """Immutable identity of one archivable GET resource."""

    __tablename__ = "get_urls"
    __table_args__ = (
        UniqueConstraint(
            "full_domain_id",
            "is_https",
            "path_digest",
            name="uq_get_urls_identity",
        ),
    )

    id: Mapped[int] = mapped_column(
        SignedInt32,
        Identity(cache=HIGH_THROUGHPUT_SEQUENCE_CACHE),
        primary_key=True,
    )
    full_domain_id: Mapped[int] = mapped_column(SignedInt32)
    is_https: Mapped[bool] = mapped_column(Boolean, nullable=False)
    path_digest: Mapped[UUID] = mapped_column(
        PostgreSQLUUID(as_uuid=True),
        nullable=False,
    )
    path: Mapped[str] = mapped_column(Text, nullable=False)


class GetUrlState(Base):
    """Narrow mutable scheduling and scoring state for exactly one GET URL."""

    __tablename__ = "get_url_states"
    __table_args__ = ()

    last_processing_attempted_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    last_processing_success_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    last_fetch_attempted_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    last_fetch_success_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    url_id: Mapped[int] = mapped_column(
        SignedInt32,
        primary_key=True,
        autoincrement=False,
    )
    score_version: Mapped[int] = mapped_column(
        SignedInt32,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    score: Mapped[int] = mapped_column(
        SignedInt16,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    topic_score: Mapped[int] = mapped_column(
        SignedInt16,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    one_hop_score: Mapped[int | None] = mapped_column(
        SignedInt16,
        nullable=True,
    )
    uncertainty: Mapped[int] = mapped_column(
        SignedInt16,
        default=100,
        server_default=text("100"),
        nullable=False,
    )
    processing_completed_count: Mapped[int] = mapped_column(
        SignedInt32,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    processing_consecutive_failures: Mapped[int] = mapped_column(
        SignedInt16,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    last_http_status: Mapped[int | None] = mapped_column(SignedInt16, nullable=True)
    last_processing_error_kind: Mapped[GetUrlErrorKind | None] = mapped_column(
        SignedInt16Enum(GetUrlErrorKind, unknown_result=GetUrlErrorKind.UNKNOWN),
        nullable=True,
    )
    last_fetch_error_kind: Mapped[GetUrlErrorKind | None] = mapped_column(
        SignedInt16Enum(GetUrlErrorKind, unknown_result=GetUrlErrorKind.UNKNOWN),
        nullable=True,
    )
    suppression_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)


class PostUrl(Base):
    """One POST endpoint dialect (form vs JSON). Never queued or retried."""

    __tablename__ = "post_urls"
    __table_args__ = (
        UniqueConstraint(
            "full_domain_id",
            "is_https",
            "path_digest",
            "request_content_type_code",
            name="uq_post_urls_identity",
        ),
    )

    id: Mapped[int] = mapped_column(
        SignedInt32,
        Identity(cache=HIGH_THROUGHPUT_SEQUENCE_CACHE),
        primary_key=True,
    )
    full_domain_id: Mapped[int] = mapped_column(SignedInt32)
    request_content_type_code: Mapped[int] = mapped_column(SignedInt16)
    is_https: Mapped[bool] = mapped_column(Boolean, nullable=False)
    path_digest: Mapped[UUID] = mapped_column(
        PostgreSQLUUID(as_uuid=True),
        nullable=False,
    )
    path: Mapped[str] = mapped_column(Text, nullable=False)


class SweepState(Base):
    """Single-row durable snapshot for one ID-ordered sweep round."""

    __tablename__ = "sweep_state"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_sweep_state_singleton"),
        CheckConstraint(
            "cursor >= 0",
            name="ck_sweep_state_cursor_non_negative",
        ),
        CheckConstraint(
            "sweep_started_at >= 0",
            name="ck_sweep_state_started_project_second",
        ),
        CheckConstraint(
            "fixed_tail >= 0",
            name="ck_sweep_state_fixed_tail_non_negative",
        ),
        CheckConstraint(
            "cursor <= fixed_tail",
            name="ck_sweep_state_cursor_within_fixed_tail",
        ),
        CheckConstraint(
            "threshold_round BETWEEN 0 AND 1000000",
            name="ck_sweep_state_threshold_range",
        ),
        CheckConstraint(
            "length(urgency_policy_version) BETWEEN 1 AND 64",
            name="ck_sweep_state_policy_version_length",
        ),
    )

    id: Mapped[int] = mapped_column(
        SignedInt16,
        primary_key=True,
        autoincrement=False,
        default=1,
    )
    cursor: Mapped[int] = mapped_column(SignedInt32, default=0, nullable=False)
    sweep_started_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        nullable=False,
    )
    fixed_tail: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    threshold_round: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    urgency_policy_version: Mapped[str] = mapped_column(String(64), nullable=False)

class CrawlPlan(Base):
    """One package-owned periodic task with an optional apex context."""

    __tablename__ = "crawl_plans"
    __table_args__ = (
        UniqueConstraint(
            "site_ai_package_id",
            "apex_domain_id",
            "task_name",
            name="uq_crawl_plans_package_apex_task",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "interval_seconds > 0",
            name="ck_crawl_plans_interval_positive",
        ),
        CheckConstraint(
            "schedule_version >= 0",
            name="ck_crawl_plans_schedule_version_non_negative",
        ),
        CheckConstraint(
            "consecutive_failures >= 0",
            name="ck_crawl_plans_failures_non_negative",
        ),
    )

    next_run_at: Mapped[datetime] = mapped_column(
        ProjectSecond(deadline=True), nullable=False
    )  # earliest eligible start
    last_run_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    site_ai_package_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("site_ai_packages.id", ondelete="CASCADE"),
        nullable=False,
    )
    apex_domain_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id", ondelete="CASCADE"),
        nullable=True,
    )
    interval_seconds: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    schedule_version: Mapped[int] = mapped_column(
        SignedInt32,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    last_settlement_token: Mapped[UUID | None] = mapped_column(
        PostgreSQLUUID(as_uuid=True),
        nullable=True,
    )
    consecutive_failures: Mapped[int] = mapped_column(
        SignedInt16, default=0, nullable=False
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=text("true"),
        nullable=False,
    )
    task_name: Mapped[str] = mapped_column(String(200), nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)


class FullDomain(Base):
    __tablename__ = "full_domains"
    __table_args__ = (
        UniqueConstraint(
            "apex_domain_id",
            "subdomain",
            name="uq_full_domains_apex_subdomain",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id"),
    )
    subdomain: Mapped[str | None] = mapped_column(String(255), nullable=True)


class TopicPageLabelRecord(Base):
    __tablename__ = "topic_page_labels"
    __table_args__ = (
        CheckConstraint(
            "octet_length(feature_blob) BETWEEN 18 AND 16402",
            name="ck_topic_page_labels_feature_blob_size",
        ),
        CheckConstraint(
            "confidence > 0 AND confidence <= 1",
            name="ck_topic_page_labels_confidence",
        ),
        CheckConstraint(
            "length(provider) BETWEEN 1 AND 64",
            name="ck_topic_page_labels_provider_length",
        ),
        CheckConstraint(
            "(source_code = 2 AND model IS NULL) OR "
            "(source_code = 1 AND length(model) BETWEEN 1 AND 120)",
            name="ck_topic_page_labels_model_provenance",
        ),
        CheckConstraint(
            "length(prompt_version) BETWEEN 1 AND 80",
            name="ck_topic_page_labels_prompt_version_length",
        ),
        CheckConstraint(
            "jsonb_typeof(reason_codes_json) = 'array' AND "
            "jsonb_array_length(reason_codes_json) BETWEEN 1 AND 16 AND "
            "pg_column_size(reason_codes_json) <= 2048",
            name="ck_topic_page_labels_reason_codes",
        ),
        CheckConstraint(
            "jsonb_typeof(evidence_json) = 'array' AND "
            "jsonb_array_length(evidence_json) <= 16 AND "
            "pg_column_size(evidence_json) <= 8192",
            name="ck_topic_page_labels_evidence",
        ),
    )

    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    url_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("get_urls.id"),
        nullable=False,
    )
    label: Mapped[TopicPageLabel] = mapped_column(
        SignedInt16Enum(TopicPageLabel),
        nullable=False,
    )
    feature_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    confidence: Mapped[float] = mapped_column(DOUBLE_PRECISION, nullable=False)
    source_code: Mapped[int] = mapped_column(SignedInt16, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_version: Mapped[str] = mapped_column(String(80), nullable=False)
    reason_codes_json: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    evidence_json: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False)


Index(
    "ix_topic_page_labels_url_history",
    TopicPageLabelRecord.url_id,
    TopicPageLabelRecord.created_at.desc(),
    TopicPageLabelRecord.id.desc(),
)
Index(
    "ix_topic_page_labels_recent",
    TopicPageLabelRecord.created_at.desc(),
    TopicPageLabelRecord.id.desc(),
)
Index(
    "ix_topic_page_labels_url_authority",
    TopicPageLabelRecord.url_id,
    TopicPageLabelRecord.source_code.desc(),
    TopicPageLabelRecord.created_at.desc(),
    TopicPageLabelRecord.id.desc(),
)


class TopicTermCandidate(Base):
    __tablename__ = "topic_term_candidates"
    __table_args__ = (UniqueConstraint("term", name="uq_topic_term_candidates_term"),)

    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    is_approved: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    term: Mapped[str] = mapped_column(String(255), nullable=False)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    @property
    def status(self) -> TopicTermStatus:
        if self.is_approved is None:
            return TopicTermStatus.PENDING
        return TopicTermStatus.APPROVED if self.is_approved else TopicTermStatus.REJECTED

    @status.setter
    def status(self, value: TopicTermStatus | str) -> None:
        normalized = value if isinstance(value, TopicTermStatus) else TopicTermStatus(value)
        self.is_approved = (
            None
            if normalized is TopicTermStatus.PENDING
            else normalized is TopicTermStatus.APPROVED
        )


Index(
    "ix_topic_term_candidates_approval_term",
    TopicTermCandidate.is_approved,
    TopicTermCandidate.term,
    TopicTermCandidate.id,
)


class TopicKeywordMatcherState(Base):
    """Durable invalidation token for the coordinator-owned matcher."""

    __tablename__ = "topic_keyword_matcher_state"
    __table_args__ = (
        CheckConstraint(
            "id = 1",
            name="ck_topic_keyword_matcher_state_singleton",
        ),
        CheckConstraint(
            "generation >= 0",
            name="ck_topic_keyword_matcher_state_generation_non_negative",
        ),
    )

    generation: Mapped[int] = mapped_column(
        SignedInt64,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    id: Mapped[int] = mapped_column(
        SignedInt16,
        primary_key=True,
        autoincrement=False,
        default=1,
    )
