"""Add generated script run prompt evidence."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0013_add_generated_script_run_prompts"
down_revision = "0012_add_generated_script_run_benchmarks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_script_run_prompts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("generated_script_runs.id"), nullable=False),
        sa.Column("stage", sa.String(length=64), nullable=False),
        sa.Column("prompt_key", sa.String(length=160), nullable=False),
        sa.Column("prompt_version", sa.String(length=64), nullable=False),
        sa.Column("schema_name", sa.String(length=160), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("response_schema_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_generated_script_run_prompts_run_id", "generated_script_run_prompts", ["run_id"])
    op.create_index(
        "ix_generated_script_run_prompts_run_stage",
        "generated_script_run_prompts",
        ["run_id", "stage"],
    )


def downgrade() -> None:
    op.drop_index("ix_generated_script_run_prompts_run_stage", table_name="generated_script_run_prompts")
    op.drop_index("ix_generated_script_run_prompts_run_id", table_name="generated_script_run_prompts")
    op.drop_table("generated_script_run_prompts")
