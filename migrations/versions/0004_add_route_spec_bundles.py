"""Compatibility revision for removed route spec bundle experiment."""

revision = "0004_add_route_spec_bundles"
down_revision = "0003_scheduler_control_plane_cutover"
branch_labels = None
depends_on = None


def upgrade() -> None:
    return None


def downgrade() -> None:
    return None
