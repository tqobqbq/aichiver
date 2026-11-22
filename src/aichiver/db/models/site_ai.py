from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models.base import (
    Base,
    ProjectSecond,
    SignedInt16,
    SignedInt16Enum,
    SignedInt32,
    surrogate_id,
)


class ApexDomain(Base):
    __tablename__ = "apex_domains"
    __table_args__ = (
        UniqueConstraint("apex_hostname", name="uq_apex_domain_host"),
    )

    success_count: Mapped[int] = mapped_column(
        SignedInt32,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    failure_count: Mapped[int] = mapped_column(
        SignedInt32,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    id: Mapped[int] = surrogate_id(SignedInt32)
    site_ai_package_id: Mapped[int] = mapped_column(
        SignedInt32,
        default=0,
        server_default=text("0"),
        nullable=False,
        index=True,
    )
    automatic_authoring_count: Mapped[int] = mapped_column(
        SignedInt16,
        default=0,
        server_default=text("0"),
        nullable=False,
    )
    status: Mapped[ApexDomainStatus] = mapped_column(
        SignedInt16Enum(ApexDomainStatus),
        default=ApexDomainStatus.ACTIVE,
        server_default=text(str(ApexDomainStatus.ACTIVE.code)),
        nullable=False,
    )
    apex_hostname: Mapped[str] = mapped_column(String(255))


class ApexRateLimitPolicy(Base):
    """An optional per-apex replacement for the deployment's default windows."""

    __tablename__ = "apex_rate_limit_policies"

    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32, ForeignKey("apex_domains.id"), primary_key=True, autoincrement=False,
    )
    windows: Mapped[list[list[int]]] = mapped_column(JSONB, nullable=False)


class ApexRateLimitWindow(Base):
    """One database-clock fixed window shared by every crawler process."""

    __tablename__ = "apex_rate_limit_windows"
    __table_args__ = (PrimaryKeyConstraint("apex_domain_id", "duration_seconds"),)

    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32, ForeignKey("apex_domains.id"), primary_key=True, autoincrement=False,
    )
    duration_seconds: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    window_ends_at: Mapped[datetime] = mapped_column(
        ProjectSecond(deadline=True),
        nullable=False,
    )
    used_cost: Mapped[int] = mapped_column(SignedInt32, nullable=False)


class SiteAiAuthoringPolicy(Base):
    __tablename__ = "site_ai_authoring_policy"

    success_weight: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    failure_weight: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    id: Mapped[int] = mapped_column(
        SignedInt16,
        primary_key=True,
        autoincrement=False,
        default=1,
    )
    global_notes_auto: Mapped[bool] = mapped_column(Boolean, nullable=False)
    thresholds: Mapped[list[int]] = mapped_column(ARRAY(SignedInt32), nullable=False)


class SiteAiPackage(Base):
    __tablename__ = "site_ai_packages"
    __table_args__ = (
        Index(
            "uq_site_ai_packages_frontend_name",
            "frontend_registered_name",
            unique=True,
            postgresql_where=text("frontend_registered_name IS NOT NULL"),
        ),
    )

    # Bootstrap inserts the default package 0; generated packages start at 1.
    id: Mapped[int] = surrogate_id(SignedInt32, start=1)
    current_commit_oid: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    runtime_paused: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False,
    )
    frontend_registered_name: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )


class ApexBlacklistEntry(Base):
    """Persistent blacklist membership keyed by the canonical apex row."""

    __tablename__ = "apex_blacklist"

    # The key is the only apex existence check on raw-SQL blacklist writes.
    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id"),
        primary_key=True,
        autoincrement=False,
    )
