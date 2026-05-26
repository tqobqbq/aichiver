"""Add generated prompt/model offline replay work items."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0078_add_generated_prompt_model_offline_replay_work_items"
down_revision = "0077_add_generated_prompt_model_rollout_decisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_prompt_model_offline_replay_work_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("work_item_key", sa.String(length=160), nullable=False),
        sa.Column("prompt_key", sa.String(length=160), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("prompt_schema_name", sa.String(length=160), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("replay_kind", sa.String(length=64), nullable=False),
        sa.Column("replay_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("priority_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("target_prompt_version", sa.String(length=64), nullable=True),
        sa.Column("evidence_source", sa.String(length=120), nullable=False),
        sa.Column("trigger_reason_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("holdout_sample_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("candidate_run_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("work_item_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "work_item_key",
            name="uq_generated_prompt_model_offline_replay_work_items_key",
        ),
    )
    op.create_index(
        "ix_generated_prompt_model_offline_replay_work_items_status_priority",
        "generated_prompt_model_offline_replay_work_items",
        ["replay_status", "priority_score", "created_at"],
    )
    op.create_index(
        "ix_generated_prompt_model_offline_replay_work_items_prompt_status",
        "generated_prompt_model_offline_replay_work_items",
        ["prompt_key", "prompt_schema_name", "model", "replay_status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_prompt_model_offline_replay_work_items_prompt_status",
        table_name="generated_prompt_model_offline_replay_work_items",
    )
    op.drop_index(
        "ix_generated_prompt_model_offline_replay_work_items_status_priority",
        table_name="generated_prompt_model_offline_replay_work_items",
    )
    op.drop_table("generated_prompt_model_offline_replay_work_items")
