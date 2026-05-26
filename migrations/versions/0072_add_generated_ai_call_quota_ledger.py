"""Add generated AI call quota ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0072_add_generated_ai_call_quota_ledger"
down_revision = "0071_add_generated_site_crawler_selector_patch_artifacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_ai_call_quota_ledger",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("quota_entry_key", sa.String(length=160), nullable=False),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=False),
        sa.Column("stage", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("prompt_key", sa.String(length=160), nullable=True),
        sa.Column("prompt_version", sa.String(length=64), nullable=True),
        sa.Column("prompt_schema_name", sa.String(length=160), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cache_hit", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("provider_call_skipped", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("ledger_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("quota_entry_key", name="uq_generated_ai_call_quota_ledger_entry_key"),
    )
    op.create_index("ix_generated_ai_call_quota_ledger_run_id", "generated_ai_call_quota_ledger", ["run_id"])
    op.create_index(
        "ix_generated_ai_call_quota_ledger_run_stage",
        "generated_ai_call_quota_ledger",
        ["run_id", "stage"],
    )
    op.create_index(
        "ix_generated_ai_call_quota_ledger_model_created",
        "generated_ai_call_quota_ledger",
        ["model", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_generated_ai_call_quota_ledger_model_created", table_name="generated_ai_call_quota_ledger")
    op.drop_index("ix_generated_ai_call_quota_ledger_run_stage", table_name="generated_ai_call_quota_ledger")
    op.drop_index("ix_generated_ai_call_quota_ledger_run_id", table_name="generated_ai_call_quota_ledger")
    op.drop_table("generated_ai_call_quota_ledger")
