"""Cut over scheduler control plane schema."""

from alembic import op
import sqlalchemy as sa

revision = "0003_scheduler_control_plane_cutover"
down_revision = "0002_add_script_routes"
branch_labels = None
depends_on = None

_LEGACY_SCHEDULER_TABLES = ("crawl_jobs", "crawl_frontier")


def _assert_legacy_scheduler_tables_are_empty() -> None:
    bind = op.get_bind()
    non_empty_tables: list[str] = []

    for table_name in _LEGACY_SCHEDULER_TABLES:
        row_count = bind.execute(sa.text(f"SELECT COUNT(*) FROM {table_name}")).scalar_one()
        if row_count:
            non_empty_tables.append(f"{table_name}={row_count}")

    if non_empty_tables:
        tables = ", ".join(non_empty_tables)
        raise RuntimeError(
            "Refusing scheduler control-plane cutover because dropping legacy scheduler tables would discard data: "
            f"{tables}. Migrate or clear legacy scheduler state before upgrading."
        )


def upgrade() -> None:
    _assert_legacy_scheduler_tables_are_empty()

    op.add_column("urls", sa.Column("last_attempted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("urls", sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("urls", sa.Column("last_capture_id", sa.Integer(), nullable=True))
    op.add_column("urls", sa.Column("last_http_status", sa.Integer(), nullable=True))
    op.add_column("urls", sa.Column("last_error_kind", sa.String(length=64), nullable=True))
    op.add_column(
        "urls",
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
    )
    op.alter_column("urls", "consecutive_failures", server_default=None)

    op.drop_index("ix_frontier_job_status_next", table_name="crawl_frontier")
    op.drop_table("crawl_frontier")
    op.drop_table("crawl_jobs")


def downgrade() -> None:
    op.create_table(
        "crawl_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("apex_domain_id", sa.Integer(), sa.ForeignKey("apex_domains.id"), nullable=True),
        sa.Column(
            "status",
            sa.Enum("pending", "running", "paused", "completed", "failed", name="crawl_job_status"),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("started_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("root_url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=True),
        sa.Column("max_depth", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("max_urls", sa.Integer(), nullable=False, server_default="1000"),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_progress_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "crawl_frontier",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("workspace_id", sa.Integer(), sa.ForeignKey("workspaces.id"), nullable=False),
        sa.Column("crawl_job_id", sa.Integer(), sa.ForeignKey("crawl_jobs.id"), nullable=True),
        sa.Column("url_id", sa.Integer(), sa.ForeignKey("urls.id"), nullable=False),
        sa.Column("source_capture_kind", sa.String(length=16), nullable=True),
        sa.Column("source_capture_id", sa.Integer(), nullable=True),
        sa.Column("depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("suggested_priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("should_render", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "status",
            sa.Enum("queued", "claimed", "fetched", "skipped", "failed", name="frontier_status"),
            nullable=False,
            server_default="queued",
        ),
        sa.Column("next_eligible_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_deleted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_frontier_job_status_next", "crawl_frontier", ["crawl_job_id", "status", "next_eligible_at"])

    op.drop_column("urls", "consecutive_failures")
    op.drop_column("urls", "last_error_kind")
    op.drop_column("urls", "last_http_status")
    op.drop_column("urls", "last_capture_id")
    op.drop_column("urls", "last_success_at")
    op.drop_column("urls", "last_attempted_at")
