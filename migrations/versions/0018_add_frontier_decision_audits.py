"""Add frontier decision audit records."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0018_add_frontier_decision_audits"
down_revision = "0017_add_capture_search_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "frontier_decision_audits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("decision_kind", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.String(length=120), nullable=True),
        sa.Column("selected_url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("selected_url", sa.Text(), nullable=True),
        sa.Column("selected_status", sa.String(length=32), nullable=True),
        sa.Column("decision_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("counts_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_frontier_decision_audits_created", "frontier_decision_audits", ["created_at"])
    op.create_index("ix_frontier_decision_audits_selected_url", "frontier_decision_audits", ["selected_url_id"])


def downgrade() -> None:
    op.drop_index("ix_frontier_decision_audits_selected_url", table_name="frontier_decision_audits")
    op.drop_index("ix_frontier_decision_audits_created", table_name="frontier_decision_audits")
    op.drop_table("frontier_decision_audits")
