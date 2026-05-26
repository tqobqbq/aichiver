"""Add artifact storage price version ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0093_add_artifact_storage_price_versions"
down_revision = "0092_add_frontier_worker_lease_liveness_notification_claims"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "artifact_storage_price_versions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("price_version_key", sa.String(length=160), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("storage_backend", sa.String(length=64), nullable=False),
        sa.Column("storage_class", sa.String(length=64), nullable=False),
        sa.Column("region", sa.String(length=64), nullable=True),
        sa.Column("price_version", sa.String(length=64), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("storage_price_usd_per_gib_month", sa.Float(), nullable=False),
        sa.Column("request_price_usd_per_million_operations", sa.Float(), nullable=False),
        sa.Column("inventory_scan_price_usd_per_million_objects", sa.Float(), nullable=False),
        sa.Column("fixity_read_price_usd_per_gib", sa.Float(), nullable=False),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("effective_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("source", sa.String(length=120), nullable=True),
        sa.Column("price_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("price_version_key", name="uq_artifact_storage_price_versions_key"),
    )
    op.create_index(
        "ix_artifact_storage_price_versions_provider_backend",
        "artifact_storage_price_versions",
        ["provider", "storage_backend", "storage_class", "region", "status", "effective_from"],
    )


def downgrade() -> None:
    op.drop_index("ix_artifact_storage_price_versions_provider_backend", table_name="artifact_storage_price_versions")
    op.drop_table("artifact_storage_price_versions")
