from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.model_base import Base, CreatedOnlyMixin, JSONB, SoftDeleteMixin, TimestampMixin


def _enum_values(enum_cls: type) -> list[str]:
    return [member.value for member in enum_cls]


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


class FullDomain(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "full_domains"
    __table_args__ = (UniqueConstraint("apex_domain_id", "subdomain", name="uq_full_domain_parts"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), index=True)
    subdomain: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)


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
