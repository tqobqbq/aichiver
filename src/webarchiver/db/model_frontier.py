from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.model_base import Base, BigIntPk, CreatedOnlyMixin, JSONB, SoftDeleteMixin, TimestampMixin


def _enum_values(enum_cls: type) -> list[str]:
    return [member.value for member in enum_cls]


class GetUrl(TimestampMixin, SoftDeleteMixin, Base):
    """One archivable GET resource. Scheduling is sweep-based: a row is due
    when `last_attempted_at` predates the current round; there is no state
    machine and no claim lease (single crawl process per database)."""

    __tablename__ = "get_urls"
    __table_args__ = (
        UniqueConstraint("full_domain_id", "scheme_code", "path", name="uq_get_urls_identity"),
        CheckConstraint("score BETWEEN 0 AND 100", name="ck_get_urls_score_range"),
        CheckConstraint(
            "topic_score BETWEEN 0 AND 100",
            name="ck_get_urls_topic_score_range",
        ),
        CheckConstraint(
            "uncertainty BETWEEN 0 AND 100",
            name="ck_get_urls_uncertainty_range",
        ),
        Index("ix_get_urls_sweep", "id", "last_attempted_at"),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    full_domain_id: Mapped[int] = mapped_column(ForeignKey("full_domains.id"), index=True)
    scheme_code: Mapped[int] = mapped_column(ForeignKey("scheme_codes.id"))
    path: Mapped[str] = mapped_column(Text)
    original_url: Mapped[str] = mapped_column(Text)
    score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    topic_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    uncertainty: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    suppression_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_capture_id: Mapped[int | None] = mapped_column(BigIntPk, nullable=True)
    last_http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_error_kind: Mapped[str | None] = mapped_column(String(64), nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class PostUrl(TimestampMixin, SoftDeleteMixin, Base):
    """One POST endpoint dialect (form vs JSON). Never queued or retried:
    scripts fire POSTs explicitly during a capture session, and each request
    body lives on the post_captures row, not here."""

    __tablename__ = "post_urls"
    __table_args__ = (
        UniqueConstraint(
            "full_domain_id",
            "scheme_code",
            "path",
            "request_content_type_code",
            name="uq_post_urls_identity",
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    full_domain_id: Mapped[int] = mapped_column(ForeignKey("full_domains.id"), index=True)
    scheme_code: Mapped[int] = mapped_column(ForeignKey("scheme_codes.id"))
    path: Mapped[str] = mapped_column(Text)
    request_content_type_code: Mapped[int] = mapped_column(ForeignKey("content_type_codes.id"))
    original_url: Mapped[str] = mapped_column(Text)


class SweepState(Base):
    """Single-row scheduler meta. `cursor` is the completion watermark: every
    selected id at or below it has its outcome flushed, so restart rescans
    from here and the round predicate filters already-attempted rows."""

    __tablename__ = "sweep_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    cursor: Mapped[int] = mapped_column(BigIntPk, default=0, nullable=False)
    sweep_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    round_number: Mapped[int] = mapped_column(BigIntPk, default=1, nullable=False)


class CrawlPlan(Base):
    """One registered active-crawl entrypoint of a site package.

    The scheduler treats ``next_run_at`` as a not-before eligibility bound,
    not a start deadline or latency SLA. The current scheduler queries due ids
    inside fixed-tail id rounds using a Python UTC cutoff.  There is
    deliberately no ``(status, next_run_at)`` index: dispatch order remains the
    fixed-tail id round, at the accepted cost that sparse-due scans and the
    earliest-wakeup query may inspect many active rows.
    It runs ``entrypoint`` ("plans.py:incremental") under a slice budget. The
    platform knows only exception semantics: a normal
    return reschedules (or completes
    a one-shot), ``BudgetExhausted`` continues next tick, any other exception
    counts toward ``degraded`` — the repair signal. Plan failures never freeze
    the apex; the plan's own cursor lives in its package's custom tables.
    """

    __tablename__ = "crawl_plans"
    __table_args__ = (
        UniqueConstraint("route_script_id", "entrypoint", name="uq_crawl_plans_entry"),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    route_script_id: Mapped[int] = mapped_column(BigIntPk, nullable=False)
    entrypoint: Mapped[str] = mapped_column(String(200), nullable=False)
    interval_seconds: Mapped[int | None] = mapped_column(BigIntPk, nullable=True)  # NULL = one-shot
    status: Mapped[str] = mapped_column(String(20), default="active", nullable=False)  # active|paused|degraded|done
    next_run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )  # earliest eligible start
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)


class FullDomain(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "full_domains"
    __table_args__ = (
        Index(
            "uq_full_domains_apex_root",
            "apex_domain_id",
            unique=True,
            postgresql_where=text("subdomain IS NULL"),
            sqlite_where=text("subdomain IS NULL"),
        ),
        Index(
            "uq_full_domains_apex_subdomain",
            "apex_domain_id",
            "subdomain",
            unique=True,
            postgresql_where=text("subdomain IS NOT NULL"),
            sqlite_where=text("subdomain IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), index=True)
    subdomain: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)


class TopicPageLabelRecord(CreatedOnlyMixin, Base):
    __tablename__ = "topic_page_labels"

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    url_id: Mapped[int] = mapped_column(ForeignKey("get_urls.id"), index=True, nullable=False)
    label: Mapped[TopicPageLabel] = mapped_column(
        Enum(TopicPageLabel, name="topic_page_label", values_callable=_enum_values), nullable=False
    )
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class TopicTermCandidate(CreatedOnlyMixin, Base):
    __tablename__ = "topic_term_candidates"

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    term: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[TopicTermStatus] = mapped_column(
        Enum(TopicTermStatus, name="topic_term_status", values_callable=_enum_values),
        default=TopicTermStatus.PENDING,
        nullable=False,
    )
