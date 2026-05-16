"""Add frontier crawl jobs and attempt facts."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0025_add_frontier_jobs_and_attempts"
down_revision = "0024_add_topic_frontier_state_table"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "crawl_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("topic", sa.String(length=160), nullable=True),
        sa.Column("objective", sa.Text(), nullable=True),
        sa.Column("frontier_strategy", sa.String(length=64), nullable=False, server_default="single-topic-best-first"),
        sa.Column("scorer_version", sa.String(length=120), nullable=True),
        sa.Column("policy_snapshot_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("seed_urls_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stop_reason", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_crawl_jobs_status_created", "crawl_jobs", ["status", "created_at"])
    op.create_index("ix_crawl_jobs_name", "crawl_jobs", ["name"])

    op.create_table(
        "frontier_attempts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("crawl_job_id", sa.Integer(), sa.ForeignKey("crawl_jobs.id"), nullable=False),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column(
            "topic_frontier_state_id",
            sa.Integer(),
            sa.ForeignKey("topic_frontier_states.id"),
            nullable=True,
        ),
        sa.Column("frontier_lease_id", sa.Integer(), sa.ForeignKey("frontier_leases.id"), nullable=True),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="selected"),
        sa.Column("selected_priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("selected_topic_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("selected_uncertainty_score", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("selected_frontier_status", sa.String(length=32), nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("host_budget_snapshot_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_kind", sa.String(length=120), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_frontier_attempts_job_created", "frontier_attempts", ["crawl_job_id", "created_at"])
    op.create_index("ix_frontier_attempts_url_created", "frontier_attempts", ["url_id", "created_at"])
    op.create_index("ix_frontier_attempts_status", "frontier_attempts", ["status"])


def downgrade() -> None:
    op.drop_index("ix_frontier_attempts_status", table_name="frontier_attempts")
    op.drop_index("ix_frontier_attempts_url_created", table_name="frontier_attempts")
    op.drop_index("ix_frontier_attempts_job_created", table_name="frontier_attempts")
    op.drop_table("frontier_attempts")
    op.drop_index("ix_crawl_jobs_name", table_name="crawl_jobs")
    op.drop_index("ix_crawl_jobs_status_created", table_name="crawl_jobs")
    op.drop_table("crawl_jobs")
