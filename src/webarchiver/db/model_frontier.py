from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Enum, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.model_base import Base, CreatedOnlyMixin, JSONB, SoftDeleteMixin, TimestampMixin


def _enum_values(enum_cls: type) -> list[str]:
    return [member.value for member in enum_cls]


class Url(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "urls"
    __table_args__ = (
        Index(
            "uq_urls_without_request_body",
            "full_domain_id",
            "scheme_code",
            "method_code",
            "path",
            unique=True,
            postgresql_where=text("request_body_id IS NULL"),
            sqlite_where=text("request_body_id IS NULL"),
        ),
        Index(
            "uq_urls_post_without_idempotency_key",
            "full_domain_id",
            "scheme_code",
            "method_code",
            "path",
            "request_body_id",
            "request_retry_safe",
            unique=True,
            postgresql_where=text(
                "request_body_id IS NOT NULL AND idempotency_key IS NULL"
            ),
            sqlite_where=text(
                "request_body_id IS NOT NULL AND idempotency_key IS NULL"
            ),
        ),
        Index(
            "uq_urls_post_with_idempotency_key",
            "full_domain_id",
            "scheme_code",
            "method_code",
            "path",
            "request_body_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text(
                "request_body_id IS NOT NULL AND idempotency_key IS NOT NULL"
            ),
            sqlite_where=text(
                "request_body_id IS NOT NULL AND idempotency_key IS NOT NULL"
            ),
        ),
        CheckConstraint(
            "request_body_id IS NOT NULL OR "
            "(idempotency_key IS NULL AND NOT request_retry_safe)",
            name="ck_urls_get_has_no_replay_policy",
        ),
        CheckConstraint(
            "idempotency_key IS NULL OR request_retry_safe",
            name="ck_urls_key_requires_retry_safe",
        ),
        UniqueConstraint("id", "request_body_id", name="uq_urls_id_request_body"),
        Index("ix_urls_state_score", "state", "score"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    full_domain_id: Mapped[int] = mapped_column(ForeignKey("full_domains.id"), index=True)
    scheme_code: Mapped[int] = mapped_column(ForeignKey("scheme_codes.id"), index=True)
    method_code: Mapped[int] = mapped_column(ForeignKey("request_method_codes.id"), index=True)
    request_body_id: Mapped[int | None] = mapped_column(
        ForeignKey("request_bodies.id"),
        nullable=True,
    )
    request_retry_safe: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )
    idempotency_key: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
    )
    path: Mapped[str] = mapped_column(Text)
    original_url: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16), default="queued", nullable=False)
    score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    topic_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    uncertainty: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    content_signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    suppression_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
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

    id: Mapped[int] = mapped_column(primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), index=True)
    subdomain: Mapped[str | None] = mapped_column(String(255), index=True, nullable=True)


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
