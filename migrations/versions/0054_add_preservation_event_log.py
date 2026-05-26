"""Add compact preservation event log."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0054_add_preservation_event_log"
down_revision = "0053_add_artifact_storage_inventory_manifest_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "preservation_event_log",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_key", sa.String(length=96), nullable=False),
        sa.Column("preservation_event_id", sa.String(length=96), nullable=False),
        sa.Column("event_day", sa.String(length=10), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("event_outcome", sa.String(length=32), nullable=False),
        sa.Column("event_detail_bucket", sa.String(length=64), nullable=True),
        sa.Column("object_identifier_hash", sa.String(length=64), nullable=False),
        sa.Column("object_identifier_hash_prefix", sa.String(length=16), nullable=False),
        sa.Column("object_digest_prefix", sa.String(length=64), nullable=True),
        sa.Column("payload_digest_prefix", sa.String(length=64), nullable=True),
        sa.Column("object_size_bucket", sa.String(length=32), nullable=True),
        sa.Column("linking_agent_identifier_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("linking_object_identifier_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("related_capture_kind", sa.String(length=16), nullable=True),
        sa.Column("related_capture_id", sa.Integer(), nullable=True),
        sa.Column("artifact_kind", sa.String(length=16), nullable=True),
        sa.Column("artifact_id", sa.Integer(), nullable=True),
        sa.Column("event_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("event_key", name="uq_preservation_event_log_event_key"),
    )
    op.create_index(
        "ix_preservation_event_log_day_type",
        "preservation_event_log",
        ["event_day", "event_type", "id"],
    )
    op.create_index(
        "ix_preservation_event_log_object",
        "preservation_event_log",
        ["object_identifier_hash", "created_at"],
    )
    op.create_index(
        "ix_preservation_event_log_capture",
        "preservation_event_log",
        ["related_capture_kind", "related_capture_id", "created_at"],
    )
    op.create_index(
        "ix_preservation_event_log_artifact",
        "preservation_event_log",
        ["artifact_kind", "artifact_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_preservation_event_log_artifact", table_name="preservation_event_log")
    op.drop_index("ix_preservation_event_log_capture", table_name="preservation_event_log")
    op.drop_index("ix_preservation_event_log_object", table_name="preservation_event_log")
    op.drop_index("ix_preservation_event_log_day_type", table_name="preservation_event_log")
    op.drop_table("preservation_event_log")
