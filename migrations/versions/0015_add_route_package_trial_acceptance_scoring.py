"""Add route package trial acceptance scoring."""

from alembic import op
import sqlalchemy as sa

revision = "0015_add_route_package_trial_acceptance_scoring"
down_revision = "0014_add_generated_script_benchmark_datasets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "route_package_trial_runs",
        sa.Column("successful_url_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "route_package_trial_runs",
        sa.Column("failed_url_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "route_package_trial_runs",
        sa.Column("acceptance_status", sa.String(length=64), nullable=False, server_default="not_evaluated"),
    )
    op.add_column(
        "route_package_trial_runs",
        sa.Column("acceptance_reason", sa.String(length=120), nullable=False, server_default="no_trial_urls_executed"),
    )


def downgrade() -> None:
    op.drop_column("route_package_trial_runs", "acceptance_reason")
    op.drop_column("route_package_trial_runs", "acceptance_status")
    op.drop_column("route_package_trial_runs", "failed_url_count")
    op.drop_column("route_package_trial_runs", "successful_url_count")
