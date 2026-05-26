"""Add generated site crawler registry."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0046_add_generated_site_crawlers"
down_revision = "0045_add_global_ready_queue_claim_ordering"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawlers",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("crawler_key", sa.String(length=255), nullable=False),
        sa.Column("apex_domain_id", sa.Integer(), sa.ForeignKey("apex_domains.id"), nullable=True),
        sa.Column("script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=False),
        sa.Column("latest_run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=True),
        sa.Column("route_package_id", sa.Integer(), sa.ForeignKey("domain_route_packages.id"), nullable=True),
        sa.Column("site_name", sa.String(length=255), nullable=True),
        sa.Column("owner", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("deployment_status", sa.String(length=64), nullable=False, server_default="not_deployed"),
        sa.Column("schedule_status", sa.String(length=32), nullable=False, server_default="inactive"),
        sa.Column("review_status", sa.String(length=32), nullable=False, server_default="unreviewed"),
        sa.Column("scope_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("seed_urls_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("topic_objective_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("schedule_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("field_schema_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("quality_slo_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("storage_policy_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewer", sa.String(length=120), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("last_scheduled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("crawler_key", name="uq_generated_site_crawlers_crawler_key"),
    )
    op.create_index(
        "ix_generated_site_crawlers_status_next_due",
        "generated_site_crawlers",
        ["status", "next_due_at"],
    )
    op.create_index(
        "ix_generated_site_crawlers_schedule_due",
        "generated_site_crawlers",
        ["status", "schedule_status", "review_status", "next_due_at"],
    )
    op.create_index(
        "ix_generated_site_crawlers_script_status",
        "generated_site_crawlers",
        ["script_id", "status"],
    )
    op.create_index(
        "ix_generated_site_crawlers_apex_status",
        "generated_site_crawlers",
        ["apex_domain_id", "status"],
    )
    op.create_index(
        "ix_generated_site_crawlers_review_status",
        "generated_site_crawlers",
        ["review_status", "updated_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_generated_site_crawlers_review_status", table_name="generated_site_crawlers")
    op.drop_index("ix_generated_site_crawlers_apex_status", table_name="generated_site_crawlers")
    op.drop_index("ix_generated_site_crawlers_script_status", table_name="generated_site_crawlers")
    op.drop_index("ix_generated_site_crawlers_schedule_due", table_name="generated_site_crawlers")
    op.drop_index("ix_generated_site_crawlers_status_next_due", table_name="generated_site_crawlers")
    op.drop_table("generated_site_crawlers")
