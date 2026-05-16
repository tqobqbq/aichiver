"""Add frontier learning event ledger."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0027_add_frontier_learning_events"
down_revision = "0026_add_host_budget_states"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "frontier_learning_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("reviewed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewer", sa.String(length=120), nullable=True),
        sa.Column("review_status", sa.String(length=32), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("topic_frontier_state_id", sa.Integer(), sa.ForeignKey("topic_frontier_states.id"), nullable=True),
        sa.Column("frontier_attempt_id", sa.Integer(), sa.ForeignKey("frontier_attempts.id"), nullable=True),
        sa.Column("crawl_job_id", sa.Integer(), sa.ForeignKey("crawl_jobs.id"), nullable=True),
        sa.Column("host_budget_state_id", sa.Integer(), sa.ForeignKey("host_budget_states.id"), nullable=True),
        sa.Column("scorer_version", sa.String(length=120), nullable=True),
        sa.Column("policy_version", sa.String(length=120), nullable=True),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("supersedes_event_id", sa.Integer(), sa.ForeignKey("frontier_learning_events.id"), nullable=True),
        sa.Column("relates_to_event_id", sa.Integer(), sa.ForeignKey("frontier_learning_events.id"), nullable=True),
        sa.Column("before_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("after_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("evidence_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "ix_frontier_learning_events_type_source",
        "frontier_learning_events",
        ["event_type", "source"],
    )
    op.create_index(
        "ix_frontier_learning_events_url_created",
        "frontier_learning_events",
        ["url_id", "created_at"],
    )
    op.create_index(
        "ix_frontier_learning_events_reviewed",
        "frontier_learning_events",
        ["reviewed", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_frontier_learning_events_reviewed", table_name="frontier_learning_events")
    op.drop_index("ix_frontier_learning_events_url_created", table_name="frontier_learning_events")
    op.drop_index("ix_frontier_learning_events_type_source", table_name="frontier_learning_events")
    op.drop_table("frontier_learning_events")
