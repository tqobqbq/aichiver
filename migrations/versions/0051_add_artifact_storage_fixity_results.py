"""Add artifact storage fixity result ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0051_add_artifact_storage_fixity_results"
down_revision = "0050_add_site_crawler_schedule_cursor_processed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_storage_fixity_results",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.String(length=96), nullable=False),
        sa.Column("worker_id", sa.String(length=255), nullable=True),
        sa.Column("sample_day", sa.String(length=10), nullable=True),
        sa.Column("artifact_kind", sa.String(length=16), nullable=False),
        sa.Column("artifact_id", sa.Integer(), nullable=False),
        sa.Column("expected_digest_prefix", sa.String(length=64), nullable=True),
        sa.Column("actual_digest_prefix", sa.String(length=64), nullable=True),
        sa.Column("expected_content_length_bucket", sa.String(length=32), nullable=True),
        sa.Column("actual_content_length_bucket", sa.String(length=32), nullable=True),
        sa.Column("content_type_bucket", sa.String(length=64), nullable=True),
        sa.Column("verification_status", sa.String(length=32), nullable=False),
        sa.Column("error_kind", sa.String(length=120), nullable=True),
        sa.Column("bytes_read", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_artifact_storage_fixity_results_run",
        "artifact_storage_fixity_results",
        ["run_id", "id"],
    )
    op.create_index(
        "ix_artifact_storage_fixity_results_status_created",
        "artifact_storage_fixity_results",
        ["verification_status", "created_at"],
    )
    op.create_index(
        "ix_artifact_storage_fixity_results_artifact",
        "artifact_storage_fixity_results",
        ["artifact_kind", "artifact_id", "created_at"],
    )
    op.create_index(
        "ix_artifact_storage_fixity_results_digest",
        "artifact_storage_fixity_results",
        ["expected_digest_prefix", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_artifact_storage_fixity_results_digest", table_name="artifact_storage_fixity_results")
    op.drop_index("ix_artifact_storage_fixity_results_artifact", table_name="artifact_storage_fixity_results")
    op.drop_index("ix_artifact_storage_fixity_results_status_created", table_name="artifact_storage_fixity_results")
    op.drop_index("ix_artifact_storage_fixity_results_run", table_name="artifact_storage_fixity_results")
    op.drop_table("artifact_storage_fixity_results")
