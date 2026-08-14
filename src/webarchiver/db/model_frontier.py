from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import CrawlPlanStatus, TopicPageLabel, TopicTermStatus
from webarchiver.db.model_base import (
    Base,
    JSONB,
    SignedInt16,
    SignedInt16Enum,
    SignedInt32,
    SignedInt64,
)


class GetUrl(Base):
    """One archivable GET resource. Scheduling is sweep-based: a row is due
    when `last_attempted_at` predates the current round; there is no state
    machine and no claim lease (single crawl process per database)."""

    __tablename__ = "get_urls"
    __table_args__ = (
        UniqueConstraint(
            "full_domain_id",
            "is_https",
            "path_digest",
            name="uq_get_urls_identity",
        ),
    )

    last_capture_id: Mapped[int | None] = mapped_column(SignedInt64, nullable=True)
    last_attempted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    full_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("full_domains.id"),
    )
    score: Mapped[int] = mapped_column(SignedInt16, default=0, nullable=False)
    topic_score: Mapped[int] = mapped_column(SignedInt16, default=0, nullable=False)
    uncertainty: Mapped[int] = mapped_column(SignedInt16, default=100, nullable=False)
    consecutive_failures: Mapped[int] = mapped_column(SignedInt16, default=0, nullable=False)
    last_http_status: Mapped[int | None] = mapped_column(SignedInt16, nullable=True)
    is_https: Mapped[bool] = mapped_column(Boolean, nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    path_digest: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    original_url: Mapped[str] = mapped_column(Text, nullable=False)
    suppression_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)


class PostUrl(Base):
    """One POST endpoint dialect (form vs JSON). Never queued or retried:
    scripts fire POSTs explicitly during a capture session, and each request
    body lives on the post_captures row, not here."""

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

    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    full_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("full_domains.id"),
    )
    request_content_type_code: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("content_type_codes.id"),
    )
    is_https: Mapped[bool] = mapped_column(Boolean, nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    path_digest: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    original_url: Mapped[str] = mapped_column(Text, nullable=False)


class SweepState(Base):
    """Single-row scheduler meta. `cursor` is the completion watermark: every
    selected id at or below it has its outcome flushed, so restart rescans
    from here and the round predicate filters already-attempted rows."""

    __tablename__ = "sweep_state"

    sweep_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cursor: Mapped[int] = mapped_column(SignedInt32, default=0, nullable=False)
    round_number: Mapped[int] = mapped_column(SignedInt32, default=1, nullable=False)
    id: Mapped[int] = mapped_column(
        SignedInt16,
        primary_key=True,
        autoincrement=False,
        default=1,
    )


class SweepCompletion(Base):
    """Short-lived proof that one selected URL settled in one sweep round."""

    __tablename__ = "sweep_completions"

    url_id: Mapped[int] = mapped_column(
        SignedInt32,
        primary_key=True,
        autoincrement=False,
    )


class CrawlPlan(Base):
    """One logical active-crawl entrypoint owned by an apex.

    The scheduler treats ``next_run_at`` as a not-before eligibility bound,
    not a start deadline or latency SLA. The current scheduler queries due ids
    inside fixed-tail id rounds using a Python UTC cutoff.  There is
    deliberately no ``(status, next_run_at)`` index: dispatch order remains the
    fixed-tail id round, at the accepted cost that sparse-due scans and the
    earliest-wakeup query may inspect many active rows.
    It passes ``entrypoint`` to the apex's current package under a slice budget.
    The platform knows only exception semantics: a normal return reschedules
    (or completes a one-shot), ``BudgetExhausted`` continues next tick, any
    other exception counts toward ``degraded`` — the repair signal. Plan
    failures never freeze the apex; the plan's own cursor lives in its
    package's custom tables.
    """

    __tablename__ = "crawl_plans"
    __table_args__ = (
        UniqueConstraint("apex_domain_id", "entrypoint", name="uq_crawl_plans_entry"),
    )

    next_run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )  # earliest eligible start
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id", ondelete="RESTRICT"),
        nullable=False,
    )
    interval_seconds: Mapped[int | None] = mapped_column(
        SignedInt32, nullable=True
    )  # NULL = one-shot
    status: Mapped[CrawlPlanStatus] = mapped_column(
        SignedInt16Enum(CrawlPlanStatus),
        default=CrawlPlanStatus.ACTIVE,
        server_default=text(str(CrawlPlanStatus.ACTIVE.code)),
        nullable=False,
    )
    consecutive_failures: Mapped[int] = mapped_column(
        SignedInt16, default=0, nullable=False
    )
    entrypoint: Mapped[str] = mapped_column(String(200), nullable=False)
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
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    subdomain: Mapped[str | None] = mapped_column(String(255), nullable=True)


class TopicPageLabelRecord(Base):
    __tablename__ = "topic_page_labels"

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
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
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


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


class TopicTermCandidate(Base):
    __tablename__ = "topic_term_candidates"
    __table_args__ = (
        UniqueConstraint("term", name="uq_topic_term_candidates_term"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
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
