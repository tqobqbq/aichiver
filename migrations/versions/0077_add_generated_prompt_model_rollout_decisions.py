"""Add generated prompt/model rollout decisions."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0077_add_generated_prompt_model_rollout_decisions"
down_revision = "0076_add_generated_ai_budget_approvals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_prompt_model_rollout_decisions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("decision_key", sa.String(length=160), nullable=False),
        sa.Column("prompt_key", sa.String(length=160), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("prompt_schema_name", sa.String(length=160), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("decision_status", sa.String(length=32), nullable=False, server_default="recorded"),
        sa.Column("target_prompt_version", sa.String(length=64), nullable=True),
        sa.Column("evidence_source", sa.String(length=120), nullable=False),
        sa.Column("evidence_window_run_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("benchmark_pass_rate", sa.Float(), nullable=True),
        sa.Column("accepted_run_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("needs_review_run_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rejected_run_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_repair_attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("decision_reason", sa.String(length=120), nullable=True),
        sa.Column("decided_by_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("decision_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "decision_key",
            name="uq_generated_prompt_model_rollout_decisions_key",
        ),
    )
    op.create_index(
        "ix_generated_prompt_model_rollout_decisions_prompt_status",
        "generated_prompt_model_rollout_decisions",
        ["prompt_key", "prompt_schema_name", "model", "decision_status", "created_at"],
    )
    op.create_index(
        "ix_generated_prompt_model_rollout_decisions_decision_created",
        "generated_prompt_model_rollout_decisions",
        ["decision", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_prompt_model_rollout_decisions_decision_created",
        table_name="generated_prompt_model_rollout_decisions",
    )
    op.drop_index(
        "ix_generated_prompt_model_rollout_decisions_prompt_status",
        table_name="generated_prompt_model_rollout_decisions",
    )
    op.drop_table("generated_prompt_model_rollout_decisions")
