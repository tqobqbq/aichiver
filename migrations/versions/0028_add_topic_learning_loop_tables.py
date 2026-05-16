"""Add topic learning loop tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "0028_add_topic_learning_loop_tables"
down_revision = "0027_add_frontier_learning_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "topic_scorer_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("version", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="candidate"),
        sa.Column("base_version", sa.String(length=120), nullable=True),
        sa.Column("scorer_kind", sa.String(length=64), nullable=False, server_default="rule_weighted_topic_link"),
        sa.Column("weights_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("thresholds_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("evaluation_report_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_by_event_id", sa.Integer(), sa.ForeignKey("frontier_learning_events.id"), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("version", name="uq_topic_scorer_versions_version"),
    )
    op.create_index("ix_topic_scorer_versions_kind_status", "topic_scorer_versions", ["scorer_kind", "status"])

    op.create_table(
        "topic_learning_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="created"),
        sa.Column("base_scorer_version", sa.String(length=120), nullable=False),
        sa.Column("candidate_scorer_version", sa.String(length=120), nullable=True),
        sa.Column("training_snapshot_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("evaluation_report_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("auto_activation_decision_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_event_id", sa.Integer(), sa.ForeignKey("frontier_learning_events.id"), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_topic_learning_runs_status_created", "topic_learning_runs", ["status", "created_at"])
    op.create_index("ix_topic_learning_runs_candidate", "topic_learning_runs", ["candidate_scorer_version"])

    op.create_table(
        "branch_yield_metrics",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("scope_type", sa.String(length=32), nullable=False),
        sa.Column("scope_key", sa.String(length=512), nullable=False),
        sa.Column("source_url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("host_key", sa.String(length=255), nullable=True),
        sa.Column("path_signature", sa.String(length=255), nullable=True),
        sa.Column("selected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("success_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failure_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("strong_label_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("weak_label_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("irrelevant_label_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("average_topic_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("yield_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scorer_version", sa.String(length=120), nullable=False, server_default="topic-link-rule-v1"),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("scope_type", "scope_key", "scorer_version", name="uq_branch_yield_metrics_scope_version"),
    )
    op.create_index("ix_branch_yield_metrics_scope", "branch_yield_metrics", ["scope_type", "scope_key"])
    op.create_index("ix_branch_yield_metrics_yield", "branch_yield_metrics", ["yield_score"])


def downgrade() -> None:
    op.drop_index("ix_branch_yield_metrics_yield", table_name="branch_yield_metrics")
    op.drop_index("ix_branch_yield_metrics_scope", table_name="branch_yield_metrics")
    op.drop_table("branch_yield_metrics")
    op.drop_index("ix_topic_learning_runs_candidate", table_name="topic_learning_runs")
    op.drop_index("ix_topic_learning_runs_status_created", table_name="topic_learning_runs")
    op.drop_table("topic_learning_runs")
    op.drop_index("ix_topic_scorer_versions_kind_status", table_name="topic_scorer_versions")
    op.drop_table("topic_scorer_versions")
