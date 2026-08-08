"""Operator-console persistence models kept off crawl and replay hot paths."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import HumanLabelKind
from webarchiver.db.model_base import Base, BigIntPk, CreatedOnlyMixin, JSONB, TimestampMixin


def _enum_values(enum_cls: type) -> list[str]:
    return [member.value for member in enum_cls]  # type: ignore[attr-defined]


class RuntimeSetting(TimestampMixin, Base):
    """DB overlay for whitelisted runtime parameters.

    The whitelist and value validation live in the application layer; only
    already-validated JSON values are stored. Sensitive settings (connection
    strings, secrets) must never be written here.
    """

    __tablename__ = "runtime_settings"
    __table_args__ = (
        UniqueConstraint("key", name="uq_runtime_settings_key"),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    key: Mapped[str] = mapped_column(String(120), nullable=False)
    value_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(120), nullable=True)


class LlmJob(TimestampMixin, Base):
    """The bounded coordination state of one unfinished package workflow."""

    __tablename__ = "llm_jobs"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_domain_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("apex_domains.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    target_package_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("site_ai_packages.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    operation: Mapped[str] = mapped_column(String(24), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    review_instruction: Mapped[str | None] = mapped_column(Text, nullable=True)
    candidate_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claim_owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    claim_epoch: Mapped[int] = mapped_column(
        BigInteger,
        default=0,
        server_default="0",
        nullable=False,
    )
    claim_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class HumanLabel(CreatedOnlyMixin, Base):
    """Append-only human judgment over one of the supported subject tables."""

    __tablename__ = "human_labels"
    __table_args__ = (
        Index("ix_human_labels_kind_subject", "kind", "subject_kind", "subject_id"),
    )

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    kind: Mapped[HumanLabelKind] = mapped_column(
        Enum(HumanLabelKind, name="human_label_kind", values_callable=_enum_values),
        nullable=False,
    )
    subject_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    label: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    evidence_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
