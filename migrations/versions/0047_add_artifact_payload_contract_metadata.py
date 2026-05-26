"""Add artifact payload contract metadata."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0047_add_artifact_payload_contract_metadata"
down_revision = "0046_add_generated_site_crawlers"
branch_labels = None
depends_on = None


ARTIFACT_TABLES = ("get_artifacts", "post_artifacts")


def upgrade() -> None:
    for table_name in ARTIFACT_TABLES:
        op.add_column(table_name, sa.Column("payload_kind", sa.String(length=64), nullable=True))
        op.add_column(table_name, sa.Column("payload_role", sa.String(length=32), nullable=True))
        op.add_column(table_name, sa.Column("payload_storage_backend", sa.String(length=64), nullable=True))
        op.add_column(table_name, sa.Column("payload_hash_algorithm", sa.String(length=32), nullable=True))


def downgrade() -> None:
    for table_name in reversed(ARTIFACT_TABLES):
        op.drop_column(table_name, "payload_hash_algorithm")
        op.drop_column(table_name, "payload_storage_backend")
        op.drop_column(table_name, "payload_role")
        op.drop_column(table_name, "payload_kind")
