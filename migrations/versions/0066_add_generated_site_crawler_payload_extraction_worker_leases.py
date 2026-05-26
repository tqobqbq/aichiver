"""Add generated site crawler payload extraction worker leases."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0066_add_generated_site_crawler_payload_extraction_worker_leases"
down_revision = "0065_add_generated_site_crawler_payload_extraction_work_items"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_site_crawler_payload_extraction_worker_leases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("worker_id", sa.String(length=255), nullable=False),
        sa.Column("worker_id_hash_prefix", sa.String(length=16), nullable=False),
        sa.Column("worker_group", sa.String(length=96), nullable=False),
        sa.Column("lease_generation", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("renewed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_duration_seconds", sa.Integer(), nullable=False),
        sa.Column("heartbeat_interval_seconds", sa.Integer(), nullable=False),
        sa.Column("transition_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("worker_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "worker_group",
            "worker_id",
            name="uq_generated_site_crawler_payload_extraction_worker_leases_worker",
        ),
    )
    op.create_index(
        "ix_generated_site_crawler_payload_extraction_worker_leases_status_expires",
        "generated_site_crawler_payload_extraction_worker_leases",
        ["status", "expires_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_extraction_worker_leases_group_status_expires",
        "generated_site_crawler_payload_extraction_worker_leases",
        ["worker_group", "status", "expires_at"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_extraction_worker_leases_worker_hash_status",
        "generated_site_crawler_payload_extraction_worker_leases",
        ["worker_id_hash_prefix", "status"],
    )
    op.create_index(
        "ix_generated_site_crawler_payload_extraction_worker_leases_generation_status_expires",
        "generated_site_crawler_payload_extraction_worker_leases",
        ["worker_id", "lease_generation", "status", "expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_generated_site_crawler_payload_extraction_worker_leases_generation_status_expires",
        table_name="generated_site_crawler_payload_extraction_worker_leases",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_extraction_worker_leases_worker_hash_status",
        table_name="generated_site_crawler_payload_extraction_worker_leases",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_extraction_worker_leases_group_status_expires",
        table_name="generated_site_crawler_payload_extraction_worker_leases",
    )
    op.drop_index(
        "ix_generated_site_crawler_payload_extraction_worker_leases_status_expires",
        table_name="generated_site_crawler_payload_extraction_worker_leases",
    )
    op.drop_table("generated_site_crawler_payload_extraction_worker_leases")
