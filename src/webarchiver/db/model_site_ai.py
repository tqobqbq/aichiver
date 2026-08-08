from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from webarchiver.db.model_base import Base, BigIntPk, JSONB, SoftDeleteMixin, TimestampMixin


class ApexDomain(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "apex_domains"
    __table_args__ = (UniqueConstraint("apex_hostname", name="uq_apex_domain_host"),)

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_hostname: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(50), default="active")
    seen_http: Mapped[bool] = mapped_column(Boolean, default=False)
    seen_https: Mapped[bool] = mapped_column(Boolean, default=True)
    crawl_count: Mapped[int] = mapped_column(Integer, default=0)
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    site_ai_package_id: Mapped[int] = mapped_column(
        BigIntPk,
        ForeignKey("site_ai_packages.id", ondelete="RESTRICT"),
        default=0,
        server_default=text("0"),
        nullable=False,
        index=True,
    )
    pending_site_ai_package_id: Mapped[int | None] = mapped_column(
        BigIntPk,
        ForeignKey("site_ai_packages.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    site_ai_package_waiting: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )
    notes_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class ApexRateLimitWindow(Base):
    """One database-clock fixed window shared by every crawler process."""

    __tablename__ = "apex_rate_limit_windows"
    __table_args__ = (
        CheckConstraint("duration_ns > 0", name="ck_apex_rate_limit_duration_positive"),
        CheckConstraint("used_cost >= 0", name="ck_apex_rate_limit_used_cost_nonnegative"),
        CheckConstraint(
            "window_ends_at > window_started_at",
            name="ck_apex_rate_limit_window_order",
        ),
    )

    apex_hostname: Mapped[str] = mapped_column(String(255), primary_key=True)
    duration_ns: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    window_ends_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    used_cost: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SiteAiPackage(TimestampMixin, Base):
    __tablename__ = "site_ai_packages"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    status: Mapped[str] = mapped_column(
        String(16),
        default="updating",
        server_default=text("'updating'"),
        nullable=False,
    )


class ProxyEndpoint(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "proxy_endpoints"
    __table_args__ = (UniqueConstraint("proxy_url", name="uq_proxy_endpoints_url"),)

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    proxy_url: Mapped[str] = mapped_column(String(500), nullable=False)
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    weight: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    health: Mapped[str] = mapped_column(String(16), default="unknown", nullable=False)
    success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ApexSession(TimestampMixin, Base):
    __tablename__ = "apex_sessions"
    __table_args__ = (UniqueConstraint("apex_domain_id", name="uq_apex_sessions_apex"),)

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False)
    cookies_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    sticky_proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxy_endpoints.id"), nullable=True)
    auth_state: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    tier_floor: Mapped[str] = mapped_column(String(24), default="requests", nullable=False)
    flags_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    user_agent: Mapped[str | None] = mapped_column(Text, nullable=True)
    cookies_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ApexCredential(TimestampMixin, Base):
    __tablename__ = "apex_credentials"
    __table_args__ = (UniqueConstraint("apex_domain_id", name="uq_apex_credentials_apex"),)

    id: Mapped[int] = mapped_column(BigIntPk, primary_key=True)
    apex_domain_id: Mapped[int] = mapped_column(ForeignKey("apex_domains.id"), nullable=False)
    login_url: Mapped[str] = mapped_column(Text, nullable=False)
    login_kind: Mapped[str] = mapped_column(String(16), default="form_post", nullable=False)
    username_field: Mapped[str | None] = mapped_column(String(120), nullable=True)
    password_field: Mapped[str | None] = mapped_column(String(120), nullable=True)
    extra_fields_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    username_enc: Mapped[str] = mapped_column(Text, nullable=False)
    secret_enc: Mapped[str] = mapped_column(Text, nullable=False)
    success_markers_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
