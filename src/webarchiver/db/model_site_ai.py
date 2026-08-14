from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.enums import ApexDomainStatus, ProxyHealth
from webarchiver.db.model_base import (
    Base,
    JSONB,
    SignedInt16,
    SignedInt16Enum,
    SignedInt32,
    SignedInt64,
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

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    crawl_count: Mapped[int] = mapped_column(SignedInt32, default=0)
    success_count: Mapped[int] = mapped_column(SignedInt32, default=0)
    failure_count: Mapped[int] = mapped_column(SignedInt32, default=0)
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
    seen_http: Mapped[bool] = mapped_column(Boolean, default=False)
    seen_https: Mapped[bool] = mapped_column(Boolean, default=True)
    site_ai_package_waiting: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    is_deleted: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )
    apex_hostname: Mapped[str] = mapped_column(String(255))
    notes_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ApexRateLimitWindow(Base):
    """One database-clock fixed window shared by every crawler process."""

    __tablename__ = "apex_rate_limit_windows"
    __table_args__ = (
        CheckConstraint("duration_ns > 0", name="ck_apex_rate_limit_duration_positive"),
        CheckConstraint(
            "window_ends_at > window_started_at",
            name="ck_apex_rate_limit_window_order",
        ),
        PrimaryKeyConstraint("apex_hostname", "duration_ns"),
    )

    duration_ns: Mapped[int] = mapped_column(SignedInt64, primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    window_ends_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    used_cost: Mapped[int] = mapped_column(SignedInt32, nullable=False)
    apex_hostname: Mapped[str] = mapped_column(String(255), primary_key=True)


class SiteAiPackage(Base):
    __tablename__ = "site_ai_packages"

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )


class ProxyEndpoint(Base):
    __tablename__ = "proxy_endpoints"
    __table_args__ = (UniqueConstraint("proxy_url", name="uq_proxy_endpoints_url"),)

    success_count: Mapped[int] = mapped_column(SignedInt64, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(SignedInt64, default=0, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cooldown_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    weight: Mapped[int] = mapped_column(SignedInt16, default=100, nullable=False)
    health: Mapped[ProxyHealth] = mapped_column(
        SignedInt16Enum(ProxyHealth),
        default=ProxyHealth.UNKNOWN,
        server_default=text(str(ProxyHealth.UNKNOWN.code)),
        nullable=False,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_deleted: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        nullable=False,
    )
    proxy_url: Mapped[str] = mapped_column(String(500), nullable=False)
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)


class ApexSession(Base):
    __tablename__ = "apex_sessions"

    cookies_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id"),
        primary_key=True,
    )
    sticky_proxy_id: Mapped[int | None] = mapped_column(
        SignedInt32,
        ForeignKey("proxy_endpoints.id"),
        nullable=True,
    )
    login_succeeded: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    browser_floor: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    cookies_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    flags_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)


class ApexCredential(Base):
    __tablename__ = "apex_credentials"

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id"),
        primary_key=True,
    )
    browser_login: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    login_url: Mapped[str] = mapped_column(Text, nullable=False)
    username_field: Mapped[str | None] = mapped_column(String(120), nullable=True)
    password_field: Mapped[str | None] = mapped_column(String(120), nullable=True)
    extra_fields_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    username_enc: Mapped[str] = mapped_column(Text, nullable=False)
    secret_enc: Mapped[str] = mapped_column(Text, nullable=False)
    success_markers_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
