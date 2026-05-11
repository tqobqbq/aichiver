"""Add generated script run audit records."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0011_add_generated_script_runs"
down_revision = "0010_drop_script_routes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_script_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("script_id", sa.Integer(), sa.ForeignKey("crawler_scripts.id"), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("pipeline_stage", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False, server_default="generated"),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column("provider_id", sa.String(length=120), nullable=True),
        sa.Column("provider_name", sa.String(length=120), nullable=True),
        sa.Column("base_url", sa.Text(), nullable=True),
        sa.Column("wire_api", sa.String(length=64), nullable=True),
        sa.Column("acceptance_status", sa.String(length=64), nullable=True),
        sa.Column("acceptance_reason", sa.String(length=120), nullable=True),
        sa.Column("samples_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("profile_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("generation_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("evaluation_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("registration_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("lineage_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_generated_script_runs_script_id", "generated_script_runs", ["script_id"])
    op.create_index("ix_generated_script_runs_script_stage", "generated_script_runs", ["script_id", "pipeline_stage"])


def downgrade() -> None:
    op.drop_index("ix_generated_script_runs_script_stage", table_name="generated_script_runs")
    op.drop_index("ix_generated_script_runs_script_id", table_name="generated_script_runs")
    op.drop_table("generated_script_runs")
