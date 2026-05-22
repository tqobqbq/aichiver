"""Add capture payload digest index."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0037_add_capture_payload_digest_index"
down_revision = "0036_add_replay_urlkey_capture_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "capture_payload_digest_index",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("payload_digest", sa.String(length=71), nullable=False),
        sa.Column("digest_prefix", sa.String(length=16), nullable=False),
        sa.Column("shard_id", sa.Integer(), nullable=False),
        sa.Column("content_length", sa.Integer(), nullable=False),
        sa.Column("content_length_bucket_bytes", sa.Integer(), nullable=False),
        sa.Column("content_type_code", sa.Integer(), sa.ForeignKey("content_type_codes.id"), nullable=True),
        sa.Column("capture_kind", sa.String(length=16), nullable=False),
        sa.Column("capture_id", sa.Integer(), nullable=False),
        sa.Column("artifact_id", sa.Integer(), sa.ForeignKey("get_artifacts.id"), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("capture_kind", "capture_id", name="uq_capture_payload_digest_index_capture"),
    )
    op.create_index(
        "ix_capture_payload_digest_index_lookup",
        "capture_payload_digest_index",
        ["digest_prefix", "payload_digest", "content_length", "captured_at", "capture_kind", "capture_id"],
    )
    op.create_index(
        "ix_capture_payload_digest_index_shard",
        "capture_payload_digest_index",
        ["shard_id", "digest_prefix", "captured_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_capture_payload_digest_index_shard", table_name="capture_payload_digest_index")
    op.drop_index("ix_capture_payload_digest_index_lookup", table_name="capture_payload_digest_index")
    op.drop_table("capture_payload_digest_index")
