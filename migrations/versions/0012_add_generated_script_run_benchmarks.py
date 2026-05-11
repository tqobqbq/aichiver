"""Add generated script run benchmark evidence."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0012_add_generated_script_run_benchmarks"
down_revision = "0011_add_generated_script_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_script_run_benchmarks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=False),
        sa.Column("trial_index", sa.Integer(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("success", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("capture_kind", sa.String(length=16), nullable=True),
        sa.Column("capture_id", sa.Integer(), nullable=True),
        sa.Column("error_kind", sa.String(length=120), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_generated_script_run_benchmarks_run_id", "generated_script_run_benchmarks", ["run_id"])
    op.create_index(
        "ix_generated_script_run_benchmarks_run",
        "generated_script_run_benchmarks",
        ["run_id", "trial_index"],
    )


def downgrade() -> None:
    op.drop_index("ix_generated_script_run_benchmarks_run", table_name="generated_script_run_benchmarks")
    op.drop_index("ix_generated_script_run_benchmarks_run_id", table_name="generated_script_run_benchmarks")
    op.drop_table("generated_script_run_benchmarks")
