"""Add generated site crawler selector repair approvals."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0068_add_generated_site_crawler_selector_repair_approvals"
down_revision = "0067_add_generated_site_crawler_selector_repair_trials"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_selector_repair_approvals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("approval_key", sa.String(length=160), nullable=False),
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
        sa.Column("reviewer_id_hash_prefix", sa.String(length=16), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("approval_status", sa.String(length=64), nullable=False),
        sa.Column("field_name_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("selector_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("candidate_success_rate", sa.Float(), nullable=True),
        sa.Column("min_candidate_success_rate", sa.Float(), nullable=False),
        sa.Column("evidence_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("approval_key", name="uq_generated_site_crawler_selector_repair_approvals_key"),
    )
    op.create_index(
        "ix_generated_site_crawler_selector_repair_approvals_trial",
        "generated_site_crawler_selector_repair_approvals",
        ["trial_id", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_repair_approvals_crawler_status",
        "generated_site_crawler_selector_repair_approvals",
        ["site_crawler_id", "approval_status", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_repair_approvals_field_selector",
        "generated_site_crawler_selector_repair_approvals",
        ["field_name_hash_prefix", "selector_hash_prefix"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_selector_repair_approvals_field_selector",
        table_name="generated_site_crawler_selector_repair_approvals",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_repair_approvals_crawler_status",
        table_name="generated_site_crawler_selector_repair_approvals",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_repair_approvals_trial",
        table_name="generated_site_crawler_selector_repair_approvals",
    )
    op.drop_table("generated_site_crawler_selector_repair_approvals")
