"""Add replay urlkey capture index."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0036_add_replay_urlkey_capture_index"
down_revision = "0035_add_frontier_result_commits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "replay_urlkey_capture_index",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("urlkey_hash_prefix", sa.String(length=16), nullable=False),
        sa.Column("urlkey", sa.Text(), nullable=False),
        sa.Column("timestamp", sa.String(length=14), nullable=False),
        sa.Column("capture_datetime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("capture_kind", sa.String(length=16), nullable=False),
        sa.Column("capture_id", sa.Integer(), nullable=False),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("mime", sa.String(length=255), nullable=True),
        sa.Column("digest", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("capture_kind", "capture_id", name="uq_replay_urlkey_capture_index_capture"),
    )
    op.create_index(
        "ix_replay_urlkey_capture_index_lookup",
        "replay_urlkey_capture_index",
        ["urlkey_hash_prefix", "urlkey", "timestamp", "capture_kind", "capture_id"],
    )
    op.create_index(
        "ix_replay_urlkey_capture_index_capture_datetime",
        "replay_urlkey_capture_index",
        ["capture_datetime"],
    )


def downgrade() -> None:
    op.drop_index("ix_replay_urlkey_capture_index_capture_datetime", table_name="replay_urlkey_capture_index")
    op.drop_index("ix_replay_urlkey_capture_index_lookup", table_name="replay_urlkey_capture_index")
    op.drop_table("replay_urlkey_capture_index")
