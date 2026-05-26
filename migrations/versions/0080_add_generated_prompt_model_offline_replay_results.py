"""Add generated prompt/model offline replay results."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0080_add_generated_prompt_model_offline_replay_results"
down_revision = "0079_add_generated_prompt_model_offline_replay_claims"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_prompt_model_offline_replay_results",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("result_key", sa.String(length=160), nullable=False),
        sa.Column("work_item_id", sa.Integer(), nullable=True),
        sa.Column("work_item_key_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("prompt_key", sa.String(length=160), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("prompt_schema_name", sa.String(length=160), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("replay_kind", sa.String(length=64), nullable=False),
        sa.Column("result_status", sa.String(length=32), nullable=False),
        sa.Column("replayed_sample_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("passed_sample_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_sample_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("score_pass_rate", sa.Float(), nullable=True),
        sa.Column("evidence_source", sa.String(length=120), nullable=False),
        sa.Column("artifact_digest_prefix", sa.String(length=32), nullable=True),
        sa.Column("worker_id_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("claim_token_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "result_key",
            name="uq_generated_prompt_model_offline_replay_results_key",
        ),
    )
    op.create_index(
        "ix_generated_prompt_model_offline_replay_results_prompt_created",
        "generated_prompt_model_offline_replay_results",
        ["prompt_key", "prompt_schema_name", "model", "created_at"],
    )
    op.create_index(
        "ix_generated_prompt_model_offline_replay_results_status_created",
        "generated_prompt_model_offline_replay_results",
        ["result_status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_prompt_model_offline_replay_results_status_created",
        table_name="generated_prompt_model_offline_replay_results",
    )
    op.drop_index(
        "ix_generated_prompt_model_offline_replay_results_prompt_created",
        table_name="generated_prompt_model_offline_replay_results",
    )
    op.drop_table("generated_prompt_model_offline_replay_results")
