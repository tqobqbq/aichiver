from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models.base import (
    Base,
    ProjectSecond,
    SignedInt16,
    SignedInt16Enum,
    SignedInt32,
)


class ApexDomain(Base):
    __tablename__ = "apex_domains"
    __table_args__ = (
        UniqueConstraint("apex_hostname", name="uq_apex_domain_host"),
        Index(
            "ix_apex_domains_pending_site_ai_package_id",
            "pending_site_ai_package_id",
            postgresql_where=text("pending_site_ai_package_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    site_ai_package_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("site_ai_packages.id", ondelete="RESTRICT"),
        default=0,
        server_default=text("0"),
        nullable=False,
        index=True,
    )
    pending_site_ai_package_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        ForeignKey("site_ai_packages.id", ondelete="RESTRICT"),
        nullable=True,
    )
    status: Mapped[ApexDomainStatus] = mapped_column(
        SignedInt16Enum(ApexDomainStatus),
        default=ApexDomainStatus.ACTIVE,
        server_default=text(str(ApexDomainStatus.ACTIVE.code)),
        nullable=False,
    )
    site_ai_package_waiting: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    apex_hostname: Mapped[str] = mapped_column(String(255))


class ApexRateLimitWindow(Base):
    """One database-clock fixed window shared by every crawler process."""

    __tablename__ = "apex_rate_limit_windows"
    __table_args__ = (PrimaryKeyConstraint("apex_hostname", "duration_seconds"),)

    duration_seconds: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    window_ends_at: Mapped[datetime] = mapped_column(
        ProjectSecond(deadline=True),
        nullable=False,
    )
    used_cost: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    apex_hostname: Mapped[str] = mapped_column(String(255), primary_key=True)


class SiteAiPackage(Base):
    __tablename__ = "site_ai_packages"
    __table_args__ = (
        CheckConstraint(
            "(current_commit_oid IS NULL OR current_commit_oid <> '') AND "
            "((id = 0 AND current_commit_oid IS NULL) OR "
            "(id <> 0 AND (NOT is_active OR current_commit_oid IS NOT NULL)))",
            name="ck_site_ai_packages_current_commit",
        ),
        CheckConstraint(
            "(frontend_registered_name IS NULL) = (frontend_static_root IS NULL)",
            name="ck_site_ai_packages_frontend_shape",
        ),
        Index(
            "uq_site_ai_packages_frontend_name",
            "frontend_registered_name",
            unique=True,
            postgresql_where=text("frontend_registered_name IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    current_commit_oid: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )
    frontend_registered_name: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    frontend_static_root: Mapped[str | None] = mapped_column(String(500), nullable=True)


class ApexBlacklistEntry(Base):
    """Persistent blacklist membership keyed by the canonical apex row."""

    __tablename__ = "apex_blacklist"

    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )


class FrontendReleaseManifest(Base):
    __tablename__ = "site_ai_frontend_release_manifests"
    __table_args__ = (
        CheckConstraint(
            "(registered_name IS NULL AND static_root IS NULL) OR "
            "(registered_name IS NOT NULL AND static_root IS NOT NULL)",
            name="ck_site_ai_frontend_release_manifest_shape",
        ),
    )

    package_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("site_ai_packages.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    package_revision: Mapped[str] = mapped_column(String(43), primary_key=True)
    source_revision: Mapped[str] = mapped_column(String(128), nullable=False)
    registered_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    static_root: Mapped[str | None] = mapped_column(String(500), nullable=True)
    superseded_until: Mapped[datetime | None] = mapped_column(
        ProjectSecond(deadline=True), nullable=True
    )
