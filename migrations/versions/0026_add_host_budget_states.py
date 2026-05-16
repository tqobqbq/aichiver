"""Add host budget state records."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0026_add_host_budget_states"
down_revision = "0025_add_frontier_jobs_and_attempts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "host_budget_states",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("apex_domain_id", sa.Integer(), sa.ForeignKey("apex_domains.id"), nullable=False),
        sa.Column("host_key", sa.String(length=255), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recent_success_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("recent_failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("crawl_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("in_flight_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("allowed_concurrency", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("rolling_latency_ms", sa.Integer(), nullable=True),
        sa.Column("rolling_yield_score", sa.Integer(), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_policy_update_source", sa.String(length=120), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("apex_domain_id", name="uq_host_budget_states_apex_domain"),
    )
    op.create_index(
        "ix_host_budget_states_status_cooldown",
        "host_budget_states",
        ["status", "cooldown_until"],
    )
    op.create_index("ix_host_budget_states_host_key", "host_budget_states", ["host_key"])


def downgrade() -> None:
    op.drop_index("ix_host_budget_states_host_key", table_name="host_budget_states")
    op.drop_index("ix_host_budget_states_status_cooldown", table_name="host_budget_states")
    op.drop_table("host_budget_states")
