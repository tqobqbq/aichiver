from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PostgreSQLUUID
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import (
    GetUrlErrorKind,
    PageLabelSource,
    PageDiscoveryLabel,
    TopicPageLabel,
    LabelArm,
    UrlKind,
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


# New-URL lane order, lowest first.
FRONTIER_RANK_TRUSTED = 0   # linked from a trusted page
FRONTIER_RANK_ADMITTED = 1  # linked from a page at the admission percentile, or by a keyword link
FRONTIER_RANK_HOP = 2       # explicit submission, or a link of a page that a trusted page linked to
FRONTIER_RANK_EXPLORED = 3  # random exploration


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
    __table_args__ = (
        Index(
            "ix_get_url_states_new_lane", "frontier_rank", "url_id",
            postgresql_where=text(
                "last_processing_attempted_at IS NULL AND admitted AND suppression_reason IS NULL"
            ),
        ),
    )

    learning_capture_id: Mapped[int | None] = mapped_column(SignedInt64, nullable=True)
    last_processing_attempted_at: Mapped[datetime | None] = mapped_column(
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
    processing_completed_count: Mapped[int] = mapped_column(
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
    # This page's percentile in the reference sample (per mille) when it was last scored.
    page_pct: Mapped[int | None] = mapped_column(SignedInt16, nullable=True)
    # Best discovering parent's reference percentile (per mille); None without a scored parent.
    best_parent_pct: Mapped[int | None] = mapped_column(SignedInt16, nullable=True)
    # New-URL lane order: the best FRONTIER_RANK_* any admission of this URL earned.
    frontier_rank: Mapped[int] = mapped_column(
        SignedInt16, default=FRONTIER_RANK_HOP, server_default=text(str(FRONTIER_RANK_HOP)), nullable=False,
    )
    # Probability with which the current admission was granted, in per mille.
    admission_propensity: Mapped[int] = mapped_column(
        SignedInt16, default=1000, server_default=text("1000"), nullable=False,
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
    discovered_kind: Mapped[UrlKind] = mapped_column(
        SignedInt16Enum(UrlKind), default=UrlKind.PAGE, server_default=text("0"), nullable=False,
    )
    response_kind: Mapped[UrlKind | None] = mapped_column(SignedInt16Enum(UrlKind), nullable=True)
    admitted: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    suppression_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)


class PostUrl(Base):
    """One POST endpoint dialect; explicit requests live in capture_requests."""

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
    """Single-row durable snapshot of the recrawl round over already processed URLs."""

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

    capture_id: Mapped[int | None] = mapped_column(SignedInt64, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    url_id: Mapped[int] = mapped_column(SignedInt32, primary_key=True, autoincrement=False)
    label: Mapped[TopicPageLabel | None] = mapped_column(
        SignedInt16Enum(TopicPageLabel), nullable=True,
    )
    discovery: Mapped[PageDiscoveryLabel] = mapped_column(
        SignedInt16Enum(PageDiscoveryLabel), default=PageDiscoveryLabel.UNKNOWN,
        server_default=text("0"), nullable=False,
    )
    source: Mapped[PageLabelSource] = mapped_column(SignedInt16Enum(PageLabelSource), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_version: Mapped[str] = mapped_column(String(80), nullable=False)
    # Which labeling arm chose this page and with what probability (for unbiased estimates).
    arm: Mapped[LabelArm] = mapped_column(SignedInt16Enum(LabelArm), nullable=False)
    propensity: Mapped[float] = mapped_column(Float, nullable=False)
