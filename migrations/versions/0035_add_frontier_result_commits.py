"""Add frontier result commit ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0035_add_frontier_result_commits"
down_revision = "0034_add_frontier_worker_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "frontier_result_commits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("commit_key", sa.String(length=255), nullable=False),
        sa.Column("frontier_lease_id", sa.Integer(), sa.ForeignKey("frontier_leases.id"), nullable=False),
        sa.Column("frontier_attempt_id", sa.Integer(), sa.ForeignKey("frontier_attempts.id"), nullable=False),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column("attempt_status", sa.String(length=64), nullable=False),
        sa.Column("commit_status", sa.String(length=32), nullable=False, server_default="committed"),
        sa.Column("lease_token_hash_prefix", sa.String(length=16), nullable=True),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("commit_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("commit_key", name="uq_frontier_result_commits_commit_key"),
    )
    op.create_index(
        "ix_frontier_result_commits_lease_attempt_url_status",
        "frontier_result_commits",
        ["frontier_lease_id", "frontier_attempt_id", "url_id", "commit_status"],
    )
    op.create_index(
        "ix_frontier_result_commits_status_created",
        "frontier_result_commits",
        ["commit_status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_frontier_result_commits_status_created", table_name="frontier_result_commits")
    op.drop_index("ix_frontier_result_commits_lease_attempt_url_status", table_name="frontier_result_commits")
    op.drop_table("frontier_result_commits")
