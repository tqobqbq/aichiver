from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    ForeignKey,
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
    PageLabelSource,
    TopicPageLabel,
    TopicTermStatus,
)
from aichiver.db.models.base import (
    Base,
    HIGH_THROUGHPUT_SEQUENCE_CACHE,
    PROJECT_SECOND_NOW_SQL,
    ProjectSecond,
    SignedInt16,
    SignedInt16Enum,
    SignedInt32,
    SignedInt64,
    surrogate_id,
)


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

    id: Mapped[int] = surrogate_id(
        SignedInt32,
        cache=HIGH_THROUGHPUT_SEQUENCE_CACHE,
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
        SignedInt16Enum(GetUrlErrorKind),
        nullable=True,
    )
    last_fetch_error_kind: Mapped[GetUrlErrorKind | None] = mapped_column(
        SignedInt16Enum(GetUrlErrorKind),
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

    id: Mapped[int] = surrogate_id(
        SignedInt32,
        cache=HIGH_THROUGHPUT_SEQUENCE_CACHE,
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

    id: Mapped[int] = mapped_column(
        SignedInt16,
        primary_key=True,
        autoincrement=False,
        default=1,
    )
    # Scan positions, not URL IDs: the round-start sentinel is one below the
    # smallest signed int32 URL ID, so both need BIGINT.
    cursor: Mapped[int] = mapped_column(SignedInt64, nullable=False)
    sweep_started_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        nullable=False,
    )
    fixed_tail: Mapped[int] = mapped_column(SignedInt64, nullable=False)
    threshold_round: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    urgency_policy_state: Mapped[str] = mapped_column(Text, nullable=False)


class CrawlPlan(Base):
    """One package-owned periodic task with an optional apex context."""

    __tablename__ = "crawl_plans"

    next_run_at: Mapped[datetime] = mapped_column(
        ProjectSecond(deadline=True), nullable=False
    )  # earliest eligible start
    last_run_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    id: Mapped[int] = surrogate_id(SignedInt32)
    # Package deletion removes plans through the cascade; the apex key is the
    # only apex existence check on plan registration.
    site_ai_package_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("site_ai_packages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    apex_domain_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id"),
        nullable=True,
    )
    interval_seconds: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    schedule_version: Mapped[int] = mapped_column(
        SignedInt32,
        default=0,
        server_default=text("0"),
        nullable=False,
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

    id: Mapped[int] = surrogate_id(SignedInt32)
    apex_domain_id: Mapped[int] = mapped_column(SignedInt32)
    subdomain: Mapped[str | None] = mapped_column(String(255), nullable=True)


class TopicPageLabelRecord(Base):
    __tablename__ = "topic_page_labels"

    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    id: Mapped[int] = surrogate_id(SignedInt32)
    url_id: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    label: Mapped[TopicPageLabel] = mapped_column(
        SignedInt16Enum(TopicPageLabel),
        nullable=False,
    )
    feature_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    confidence: Mapped[float] = mapped_column(DOUBLE_PRECISION, nullable=False)
    source: Mapped[PageLabelSource] = mapped_column(SignedInt16Enum(PageLabelSource), nullable=False)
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
    TopicPageLabelRecord.source.desc(),
    TopicPageLabelRecord.created_at.desc(),
    TopicPageLabelRecord.id.desc(),
)


class TopicTermCandidate(Base):
    """One term's current streaming statistics and optional review decision."""

    __tablename__ = "topic_term_candidates"
    __table_args__ = (UniqueConstraint("term", name="uq_topic_term_candidates_term"),)

    id: Mapped[int] = surrogate_id(
        SignedInt64,
        cache=HIGH_THROUGHPUT_SEQUENCE_CACHE,
    )
    is_approved: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    term: Mapped[str] = mapped_column(String(255), nullable=False)
    positive_weight: Mapped[float] = mapped_column(
        DOUBLE_PRECISION, default=0.0, server_default=text("0"), nullable=False,
    )
    background_weight: Mapped[float] = mapped_column(
        DOUBLE_PRECISION, default=0.0, server_default=text("0"), nullable=False,
    )
    start_positive_total: Mapped[float] = mapped_column(
        DOUBLE_PRECISION, default=0.0, server_default=text("0"), nullable=False,
    )
    start_background_total: Mapped[float] = mapped_column(
        DOUBLE_PRECISION, default=0.0, server_default=text("0"), nullable=False,
    )
    started_at_units: Mapped[int] = mapped_column(
        SignedInt64, default=0, server_default=text("0"), nullable=False,
    )
    updated_at_units: Mapped[int] = mapped_column(
        SignedInt64, default=0, server_default=text("0"), nullable=False,
    )
    expires_at_units: Mapped[int] = mapped_column(
        SignedInt64, default=0, server_default=text("0"), nullable=False,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(ProjectSecond, nullable=True)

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


Index(
    "ix_topic_term_candidates_expiry",
    TopicTermCandidate.expires_at_units,
    postgresql_where=text("is_approved IS NULL"),
)


class TopicTermMiningState(Base):
    """Global text clock and exposure totals, without any document identity."""

    __tablename__ = "topic_term_mining_state"

    id: Mapped[int] = mapped_column(SignedInt16, primary_key=True, autoincrement=False)
    input_units: Mapped[int] = mapped_column(
        SignedInt64, default=0, server_default=text("0"), nullable=False,
    )
    positive_total: Mapped[float] = mapped_column(
        DOUBLE_PRECISION, default=0.0, server_default=text("0"), nullable=False,
    )
    background_total: Mapped[float] = mapped_column(
        DOUBLE_PRECISION, default=0.0, server_default=text("0"), nullable=False,
    )
    parameters_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
