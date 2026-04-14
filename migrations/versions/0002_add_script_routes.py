"""Add script_routes table."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_add_script_routes"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "script_routes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("apex_domain", sa.String(length=255), nullable=False),
        sa.Column("script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("reviewed_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_script_routes_workspace_domain_status",
        "script_routes",
        ["workspace_id", "apex_domain", "status"],
    )

    op.create_index("ix_script_routes_workspace_id", "script_routes", ["workspace_id"])
    op.create_index("ix_script_routes_apex_domain", "script_routes", ["apex_domain"])
    op.create_index("ix_script_routes_script_id", "script_routes", ["script_id"])


def downgrade() -> None:
    op.drop_index("ix_script_routes_workspace_domain_status", table_name="script_routes")
    op.drop_index("ix_script_routes_workspace_id", table_name="script_routes")
    op.drop_index("ix_script_routes_apex_domain", table_name="script_routes")
    op.drop_index("ix_script_routes_script_id", table_name="script_routes")
    op.drop_table("script_routes")
