"""Add generated site crawler selector repair trials."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0067_add_generated_site_crawler_selector_repair_trials"
down_revision = "0066_add_generated_site_crawler_payload_extraction_worker_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_selector_repair_trials",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("trial_key", sa.String(length=160), nullable=False),
        sa.Column("request_id", sa.Integer(), sa.ForeignKey("generated_crawler_automation_requests.id"), nullable=False),
        sa.Column("site_crawler_id", sa.Integer(), sa.ForeignKey("generated_site_crawlers.id"), nullable=True),
        sa.Column("generated_run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=True),
        sa.Column("script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=True),
        sa.Column("source_profile", sa.String(length=160), nullable=False),
        sa.Column("trial_status", sa.String(length=64), nullable=False),
        sa.Column("field_name_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("selector_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("candidate_strategy", sa.String(length=96), nullable=True),
        sa.Column("candidate_success_rate", sa.Float(), nullable=True),
        sa.Column("sampled_source_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_artifact_read_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("source_bytes_read", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_source_bytes", sa.Integer(), nullable=False),
        sa.Column("max_candidate_selectors", sa.Integer(), nullable=False),
        sa.Column("min_candidate_success_rate", sa.Float(), nullable=False),
        sa.Column("evidence_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("trial_key", name="uq_generated_site_crawler_selector_repair_trials_key"),
    )
    op.create_index(
        "ix_generated_site_crawler_selector_repair_trials_request",
        "generated_site_crawler_selector_repair_trials",
        ["request_id", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_repair_trials_crawler_status",
        "generated_site_crawler_selector_repair_trials",
        ["site_crawler_id", "trial_status", "created_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_selector_repair_trials_field_selector",
        "generated_site_crawler_selector_repair_trials",
        ["field_name_hash_prefix", "selector_hash_prefix"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_selector_repair_trials_field_selector",
        table_name="generated_site_crawler_selector_repair_trials",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_repair_trials_crawler_status",
        table_name="generated_site_crawler_selector_repair_trials",
    )
    op.drop_index(
        "ix_generated_site_crawler_selector_repair_trials_request",
        table_name="generated_site_crawler_selector_repair_trials",
    )
    op.drop_table("generated_site_crawler_selector_repair_trials")
