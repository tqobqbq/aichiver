"""Add generated site crawler selector update proposals."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0069_add_generated_site_crawler_selector_update_proposals"
down_revision = "0068_add_generated_site_crawler_selector_repair_approvals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_selector_update_proposals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("proposal_key", sa.String(length=160), nullable=False),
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
        sa.Column("proposal_status", sa.String(length=64), nullable=False),
        sa.Column("field_name_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("selector_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("candidate_strategy", sa.String(length=96), nullable=True),
        sa.Column("candidate_success_rate", sa.Float(), nullable=True),
        sa.Column("min_candidate_success_rate", sa.Float(), nullable=False),
        sa.Column("proposal_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("proposal_key", name="uq_generated_site_crawler_selector_update_proposals_key"),
    )
    op.create_index(
        "ix_generated_site_crawler_selector_update_proposals_approval",
        "generated_site_crawler_selector_update_proposals",
        ["approval_id", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_update_proposals_crawler_status",
        "generated_site_crawler_selector_update_proposals",
        ["site_crawler_id", "proposal_status", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_update_proposals_field_selector",
        "generated_site_crawler_selector_update_proposals",
        ["field_name_hash_prefix", "selector_hash_prefix"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_selector_update_proposals_field_selector",
        table_name="generated_site_crawler_selector_update_proposals",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_update_proposals_crawler_status",
        table_name="generated_site_crawler_selector_update_proposals",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_update_proposals_approval",
        table_name="generated_site_crawler_selector_update_proposals",
    )
    op.drop_table("generated_site_crawler_selector_update_proposals")
