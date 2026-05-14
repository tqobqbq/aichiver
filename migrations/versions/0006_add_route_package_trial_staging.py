"""Add route package trial staging tables."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0006_add_route_package_trial_staging"
down_revision = "0005_add_domain_route_packages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    trial_status = postgresql.ENUM("running", "promoted", "rejected", name="route_package_trial_status", create_type=False)
    blocked_status = postgresql.ENUM(
        "blocked_trial_quota",
        "released",
        "fallback",
        name="route_package_blocked_url_status",
        create_type=False,
    )
    trial_status.create(op.get_bind(), checkfirst=True)
    blocked_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "route_package_trial_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("package_id", sa.Integer(), sa.ForeignKey("domain_route_packages.id"), nullable=False),
        sa.Column("status", trial_status, nullable=False, server_default="running"),
        sa.Column("schema_name", sa.String(length=255), nullable=False),
        sa.Column("artifact_namespace", sa.Text(), nullable=False),
        sa.Column("max_trial_urls", sa.Integer(), nullable=False, server_default="10"),
        sa.Column("executed_url_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("promotion_policy", sa.String(length=32), nullable=False, server_default="promote_all"),
        sa.Column("promoted_schema_name", sa.String(length=255), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("promoted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_rp_trial_runs_package_status", "route_package_trial_runs", ["package_id", "status"])
    op.create_index("ix_route_package_trial_runs_package_id", "route_package_trial_runs", ["package_id"])
    op.create_unique_constraint("uq_rp_trial_runs_schema_name", "route_package_trial_runs", ["schema_name"])

    op.create_table(
        "route_package_blocked_urls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("package_id", sa.Integer(), sa.ForeignKey("domain_route_packages.id"), nullable=False),
        sa.Column("trial_run_id", sa.Integer(), sa.ForeignKey("route_package_trial_runs.id"), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("status", blocked_status, nullable=False, server_default="blocked_trial_quota"),
        sa.Column("blocked_reason", sa.String(length=120), nullable=False, server_default="trial_quota_exhausted"),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_rp_blocked_urls_package_status", "route_package_blocked_urls", ["package_id", "status"])
    op.create_index("ix_route_package_blocked_urls_package_id", "route_package_blocked_urls", ["package_id"])
    op.create_index("ix_route_package_blocked_urls_trial_run_id", "route_package_blocked_urls", ["trial_run_id"])


def downgrade() -> None:
    op.drop_index("ix_route_package_blocked_urls_trial_run_id", table_name="route_package_blocked_urls")
    op.drop_index("ix_route_package_blocked_urls_package_id", table_name="route_package_blocked_urls")
    op.drop_index("ix_rp_blocked_urls_package_status", table_name="route_package_blocked_urls")
    op.drop_table("route_package_blocked_urls")

    op.drop_constraint("uq_rp_trial_runs_schema_name", "route_package_trial_runs", type_="unique")
    op.drop_index("ix_route_package_trial_runs_package_id", table_name="route_package_trial_runs")
    op.drop_index("ix_rp_trial_runs_package_status", table_name="route_package_trial_runs")
    op.drop_table("route_package_trial_runs")

    sa.Enum(name="route_package_blocked_url_status").drop(op.get_bind(), checkfirst=True)
    sa.Enum(name="route_package_trial_status").drop(op.get_bind(), checkfirst=True)
