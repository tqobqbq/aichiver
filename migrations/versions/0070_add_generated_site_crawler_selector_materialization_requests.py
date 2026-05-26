"""Add generated site crawler selector materialization requests."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0070_add_generated_site_crawler_selector_materialization_requests"
down_revision = "0069_add_generated_site_crawler_selector_update_proposals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_selector_materialization_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("request_key", sa.String(length=160), nullable=False),
        sa.Column(
            "proposal_id",
            sa.Integer(),
            sa.ForeignKey("generated_site_crawler_selector_update_proposals.id"),
            nullable=False,
        ),
        sa.Column(
            "approval_id",
            sa.Integer(),
            sa.ForeignKey("generated_site_crawler_selector_repair_approvals.id"),
            nullable=False,
        ),
        sa.Column(
            "trial_id",
            sa.Integer(),
            sa.ForeignKey("generated_site_crawler_selector_repair_trials.id"),
            nullable=False,
        ),
        sa.Column("request_id", sa.Integer(), sa.ForeignKey("generated_crawler_automation_requests.id"), nullable=False),
        sa.Column("site_crawler_id", sa.Integer(), sa.ForeignKey("generated_site_crawlers.id"), nullable=True),
        sa.Column("generated_run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=True),
        sa.Column("script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=True),
        sa.Column("materialization_kind", sa.String(length=64), nullable=False),
        sa.Column("materialization_status", sa.String(length=64), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("field_name_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("selector_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("request_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("request_key", name="uq_generated_site_crawler_selector_materialization_requests_key"),
    )
    op.create_index(
        "ix_generated_site_crawler_selector_materialization_requests_proposal",
        "generated_site_crawler_selector_materialization_requests",
        ["proposal_id", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_materialization_requests_ready",
        "generated_site_crawler_selector_materialization_requests",
        ["materialization_status", "next_attempt_at", "id"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_materialization_requests_crawler_status",
        "generated_site_crawler_selector_materialization_requests",
        ["site_crawler_id", "materialization_status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_selector_materialization_requests_crawler_status",
        table_name="generated_site_crawler_selector_materialization_requests",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_materialization_requests_ready",
        table_name="generated_site_crawler_selector_materialization_requests",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_materialization_requests_proposal",
        table_name="generated_site_crawler_selector_materialization_requests",
    )
    op.drop_table("generated_site_crawler_selector_materialization_requests")
