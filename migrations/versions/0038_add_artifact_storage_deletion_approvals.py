"""Add artifact storage deletion approvals."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0038_add_artifact_storage_deletion_approvals"
down_revision = "0037_add_capture_payload_digest_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_storage_deletion_approvals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("plan_id", sa.String(length=96), nullable=False),
        sa.Column("plan_digest", sa.String(length=71), nullable=False),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("approved_by", sa.String(length=255), nullable=False),
        sa.Column("approval_note", sa.Text(), nullable=True),
        sa.Column("candidate_delete_count", sa.Integer(), nullable=False),
        sa.Column("blocked_referenced_count", sa.Integer(), nullable=False),
        sa.Column("blocked_retention_count", sa.Integer(), nullable=False),
        sa.Column("minimum_age_seconds", sa.Integer(), nullable=False),
        sa.Column("plan_fingerprint_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_artifact_storage_deletion_approvals_plan",
        "artifact_storage_deletion_approvals",
        ["plan_id", "created_at"],
    )
    op.create_index(
        "ix_artifact_storage_deletion_approvals_decision_created",
        "artifact_storage_deletion_approvals",
        ["decision", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_artifact_storage_deletion_approvals_decision_created",
        table_name="artifact_storage_deletion_approvals",
    )
    op.drop_index("ix_artifact_storage_deletion_approvals_plan", table_name="artifact_storage_deletion_approvals")
    op.drop_table("artifact_storage_deletion_approvals")
