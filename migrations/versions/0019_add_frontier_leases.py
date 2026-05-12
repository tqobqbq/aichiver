"""Add frontier lease lifecycle records."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0019_add_frontier_leases"
down_revision = "0018_add_frontier_decision_audits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "frontier_leases",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("lease_token", sa.String(length=64), nullable=False, unique=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="claimed"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_frontier_leases_url_status", "frontier_leases", ["url_id", "status"])
    op.create_index("ix_frontier_leases_status_expires", "frontier_leases", ["status", "expires_at"])


def downgrade() -> None:
    op.drop_index("ix_frontier_leases_status_expires", table_name="frontier_leases")
    op.drop_index("ix_frontier_leases_url_status", table_name="frontier_leases")
    op.drop_table("frontier_leases")
