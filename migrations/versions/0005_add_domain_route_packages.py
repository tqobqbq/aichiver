"""Add domain_route_packages table."""

from alembic import op
import sqlalchemy as sa

revision = "0005_add_domain_route_packages"
down_revision = "0004_add_route_spec_bundles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "domain_route_packages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("apex_domain_id", sa.Integer(), sa.ForeignKey("apex_domains.id"), nullable=False),
        sa.Column("folder_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_dr_packages_domain_status", "domain_route_packages", ["apex_domain_id", "status"])
    op.create_index("ix_dr_packages_apex_domain_id", "domain_route_packages", ["apex_domain_id"])


def downgrade() -> None:
    op.drop_index("ix_dr_packages_apex_domain_id", table_name="domain_route_packages")
    op.drop_index("ix_dr_packages_domain_status", table_name="domain_route_packages")
    op.drop_table("domain_route_packages")
