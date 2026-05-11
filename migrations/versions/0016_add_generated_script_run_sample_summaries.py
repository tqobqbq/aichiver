"""Add generated script run sample summaries."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0016_add_generated_script_run_sample_summaries"
down_revision = "0015_add_route_package_trial_acceptance_scoring"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "generated_script_runs",
        sa.Column("sample_summaries_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("generated_script_runs", "sample_summaries_json")
