"""Add generated learning sample labels."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0081_add_generated_learning_sample_labels"
down_revision = "0080_add_generated_prompt_model_offline_replay_results"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_learning_sample_labels",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("label_key", sa.String(length=160), nullable=False),
        sa.Column("sample_key_hash_prefix", sa.String(length=32), nullable=False),
        sa.Column("script_id", sa.Integer(), nullable=True),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("evidence_schema_version", sa.String(length=96), nullable=False),
        sa.Column("split", sa.String(length=32), nullable=False),
        sa.Column("label_kind", sa.String(length=64), nullable=False),
        sa.Column("label_value", sa.String(length=64), nullable=False),
        sa.Column("label_status", sa.String(length=32), nullable=False, server_default="recorded"),
        sa.Column("confidence_bucket", sa.String(length=32), nullable=True),
        sa.Column("source", sa.String(length=120), nullable=False),
        sa.Column("reviewer_hash_prefix", sa.String(length=32), nullable=True),
        sa.Column("label_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("label_key", name="uq_generated_learning_sample_labels_key"),
    )
    op.create_index(
        "ix_generated_learning_sample_labels_sample_created",
        "generated_learning_sample_labels",
        ["sample_key_hash_prefix", "created_at"],
    )
    op.create_index(
        "ix_generated_learning_sample_labels_kind_value_created",
        "generated_learning_sample_labels",
        ["label_kind", "label_value", "created_at"],
    )
    op.create_index(
        "ix_generated_learning_sample_labels_split_status_created",
        "generated_learning_sample_labels",
        ["split", "label_status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_learning_sample_labels_split_status_created",
        table_name="generated_learning_sample_labels",
    )
    op.drop_index(
        "ix_generated_learning_sample_labels_kind_value_created",
        table_name="generated_learning_sample_labels",
    )
    op.drop_index(
        "ix_generated_learning_sample_labels_sample_created",
        table_name="generated_learning_sample_labels",
    )
    op.drop_table("generated_learning_sample_labels")
