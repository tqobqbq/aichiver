"""Add pending response external body metadata."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0040_add_pending_response_external_body_metadata"
down_revision = "0039_backfill_psl_apex_domains"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "pending_network_responses",
        sa.Column("body_storage_backend", sa.String(length=64), nullable=True),
    )
    op.add_column("pending_network_responses", sa.Column("body_storage_path", sa.Text(), nullable=True))
    op.add_column("pending_network_responses", sa.Column("body_digest", sa.String(length=71), nullable=True))
    op.add_column(
        "pending_network_responses",
        sa.Column("body_compression_codec", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "pending_network_responses",
        sa.Column("body_uncompressed_size", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "pending_network_responses",
        sa.Column("body_compressed_size", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "pending_network_responses",
        sa.Column("body_storage_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_index(
        "ix_pending_network_responses_body_digest",
        "pending_network_responses",
        ["body_digest"],
    )
    op.create_index(
        "ix_pending_network_responses_body_storage_path",
        "pending_network_responses",
        ["body_storage_backend", "body_storage_path"],
    )


def downgrade() -> None:
    op.drop_index("ix_pending_network_responses_body_storage_path", table_name="pending_network_responses")
    op.drop_index("ix_pending_network_responses_body_digest", table_name="pending_network_responses")
    op.drop_column("pending_network_responses", "body_storage_json")
    op.drop_column("pending_network_responses", "body_compressed_size")
    op.drop_column("pending_network_responses", "body_uncompressed_size")
    op.drop_column("pending_network_responses", "body_compression_codec")
    op.drop_column("pending_network_responses", "body_digest")
    op.drop_column("pending_network_responses", "body_storage_path")
    op.drop_column("pending_network_responses", "body_storage_backend")
