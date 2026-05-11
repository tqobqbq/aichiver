"""Align route package status names with rollout terminology."""

from alembic import op

revision = "0007_align_route_package_status_names"
down_revision = "0006_add_route_package_trial_staging"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE domain_route_packages SET status = 'validated' WHERE status = 'reviewed'")


def downgrade() -> None:
    op.execute("UPDATE domain_route_packages SET status = 'reviewed' WHERE status = 'validated'")
