from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from aichiver.db.enums import ApexDomainStatus, ProxyHealth
from aichiver.db.models.base import (
    Base,
    PROJECT_SECOND_NOW_SQL,
    ProjectSecond,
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
        CheckConstraint(
            "created_at >= 0",
            name="ck_apex_domains_created_at_project_second",
        ),
        CheckConstraint(
            "updated_at >= 0",
            name="ck_apex_domains_updated_at_project_second",
        ),
    )

    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        onupdate=text(PROJECT_SECOND_NOW_SQL),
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
        CheckConstraint(
            "window_started_at >= 0",
            name="ck_apex_rate_limit_window_started_project_second",
        ),
        CheckConstraint(
            "window_ends_at >= 0",
            name="ck_apex_rate_limit_window_ends_project_second",
        ),
        PrimaryKeyConstraint("apex_hostname", "duration_ns"),
    )

    duration_ns: Mapped[int] = mapped_column(SignedInt64, primary_key=True)
    window_started_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        nullable=False,
    )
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
            "created_at >= 0",
            name="ck_site_ai_packages_created_at_project_second",
        ),
        CheckConstraint(
            "updated_at >= 0",
            name="ck_site_ai_packages_updated_at_project_second",
        ),
    )

    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        onupdate=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default=text("false"),
        nullable=False,
    )


class UrlBlacklistRule(Base):
    __tablename__ = "url_blacklist_rules"
    __table_args__ = (
        CheckConstraint(
            "kind::text = ANY (ARRAY["
            "'exact'::text, "
            "'host'::text, "
            "'path_prefix'::text, "
            "'glob'::text"
            "])",
            name="ck_url_blacklist_rules_kind",
        ),
        CheckConstraint(
            "created_at >= 0",
            name="ck_url_blacklist_rules_created_at_project_second",
        ),
        CheckConstraint(
            "updated_at >= 0",
            name="ck_url_blacklist_rules_updated_at_project_second",
        ),
    )

    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        onupdate=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    id: Mapped[int] = mapped_column(SignedInt32, primary_key=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        default=True,
        server_default=text("true"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    pattern: Mapped[str] = mapped_column(Text, nullable=False)


class FrontendRegistration(Base):
    __tablename__ = "site_ai_frontend_registrations"
    __table_args__ = (
        UniqueConstraint(
            "registered_name",
            name="uq_site_ai_frontend_registrations_name",
        ),
        CheckConstraint(
            "created_at >= 0",
            name="ck_site_ai_frontend_registrations_created_at_project_second",
        ),
        CheckConstraint(
            "updated_at >= 0",
            name="ck_site_ai_frontend_registrations_updated_at_project_second",
        ),
    )

    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        onupdate=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    package_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("site_ai_packages.id", ondelete="CASCADE"),
        primary_key=True,
        autoincrement=False,
    )
    registered_name: Mapped[str] = mapped_column(String(120), nullable=False)
    static_root: Mapped[str] = mapped_column(String(500), nullable=False)


class FrontendReleaseManifest(Base):
    __tablename__ = "site_ai_frontend_release_manifests"
    __table_args__ = (
        CheckConstraint(
            "(registered_name IS NULL AND static_root IS NULL "
            "AND materialized_digest IS NULL) OR "
            "(registered_name IS NOT NULL AND static_root IS NOT NULL "
            "AND materialized_digest IS NOT NULL)",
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
    source_commit_oid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    registered_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    static_root: Mapped[str | None] = mapped_column(String(500), nullable=True)
    materialized_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)


class FrontendReleaseRetention(Base):
    __tablename__ = "site_ai_frontend_release_retentions"
    __table_args__ = (
        CheckConstraint(
            "superseded_until >= 0",
            name="ck_site_ai_frontend_release_retention_project_second",
        ),
    )

    superseded_until: Mapped[datetime] = mapped_column(
        ProjectSecond(deadline=True),
        nullable=False,
    )
    package_revision: Mapped[str] = mapped_column(
        String(43),
        ForeignKey(
            "site_ai_frontend_release_manifests.package_revision",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )


class ProxyEndpoint(Base):
    __tablename__ = "proxy_endpoints"
    __table_args__ = (
        UniqueConstraint("proxy_url", name="uq_proxy_endpoints_url"),
        CheckConstraint(
            "last_used_at >= 0",
            name="ck_proxy_endpoints_last_used_project_second",
        ),
        CheckConstraint(
            "last_failed_at >= 0",
            name="ck_proxy_endpoints_last_failed_project_second",
        ),
        CheckConstraint(
            "cooldown_until >= 0",
            name="ck_proxy_endpoints_cooldown_project_second",
        ),
        CheckConstraint(
            "created_at >= 0",
            name="ck_proxy_endpoints_created_at_project_second",
        ),
        CheckConstraint(
            "updated_at >= 0",
            name="ck_proxy_endpoints_updated_at_project_second",
        ),
    )

    success_count: Mapped[int] = mapped_column(SignedInt64, default=0, nullable=False)
    failure_count: Mapped[int] = mapped_column(SignedInt64, default=0, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    last_failed_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    cooldown_until: Mapped[datetime | None] = mapped_column(
        ProjectSecond(deadline=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        onupdate=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    id: Mapped[int] = mapped_column(SignedInt16, primary_key=True)
    weight: Mapped[int] = mapped_column(SignedInt16, default=100, nullable=False)
    health: Mapped[ProxyHealth] = mapped_column(
        SignedInt16Enum(ProxyHealth),
        default=ProxyHealth.UNKNOWN,
        server_default=text(str(ProxyHealth.UNKNOWN.code)),
        nullable=False,
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    proxy_url: Mapped[str] = mapped_column(String(500), nullable=False)
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)


class ApexSession(Base):
    __tablename__ = "apex_sessions"
    __table_args__ = (
        CheckConstraint(
            "cookies_updated_at >= 0",
            name="ck_apex_sessions_cookies_updated_project_second",
        ),
        CheckConstraint(
            "last_login_at >= 0",
            name="ck_apex_sessions_last_login_project_second",
        ),
        CheckConstraint(
            "created_at >= 0",
            name="ck_apex_sessions_created_at_project_second",
        ),
        CheckConstraint(
            "updated_at >= 0",
            name="ck_apex_sessions_updated_at_project_second",
        ),
    )

    cookies_updated_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        ProjectSecond, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        onupdate=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    apex_domain_id: Mapped[int] = mapped_column(
        SignedInt32,
        ForeignKey("apex_domains.id"),
        primary_key=True,
    )
    sticky_proxy_id: Mapped[int | None] = mapped_column(
        SignedInt16,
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
    __table_args__ = (
        CheckConstraint(
            "created_at >= 0",
            name="ck_apex_credentials_created_at_project_second",
        ),
        CheckConstraint(
            "updated_at >= 0",
            name="ck_apex_credentials_updated_at_project_second",
        ),
    )

    created_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        ProjectSecond,
        server_default=text(PROJECT_SECOND_NOW_SQL),
        onupdate=text(PROJECT_SECOND_NOW_SQL),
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
