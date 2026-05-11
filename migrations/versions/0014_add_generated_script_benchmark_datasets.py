"""Add generated script benchmark datasets."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0014_add_generated_script_benchmark_datasets"
down_revision = "0013_add_generated_script_run_prompts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "generated_script_benchmark_datasets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("apex_domain", sa.String(length=255), nullable=True),
        sa.Column("source", sa.String(length=64), nullable=False, server_default="manual"),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("name", name="uq_generated_script_benchmark_datasets_name"),
    )
    op.create_index(
        "ix_generated_script_benchmark_datasets_apex_domain",
        "generated_script_benchmark_datasets",
        ["apex_domain"],
    )
    op.create_table(
        "generated_script_benchmark_urls",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "dataset_id",
            sa.Integer(),
            sa.ForeignKey("generated_script_benchmark_datasets.id"),
            nullable=False,
        ),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("expected_capture_kind", sa.String(length=16), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_generated_script_benchmark_urls_dataset_id", "generated_script_benchmark_urls", ["dataset_id"])
    op.create_index(
        "ix_generated_script_benchmark_urls_dataset",
        "generated_script_benchmark_urls",
        ["dataset_id", "id"],
    )


def downgrade() -> None:
    op.drop_index("ix_generated_script_benchmark_urls_dataset", table_name="generated_script_benchmark_urls")
    op.drop_index("ix_generated_script_benchmark_urls_dataset_id", table_name="generated_script_benchmark_urls")
    op.drop_table("generated_script_benchmark_urls")
    op.drop_index(
        "ix_generated_script_benchmark_datasets_apex_domain",
        table_name="generated_script_benchmark_datasets",
    )
    op.drop_table("generated_script_benchmark_datasets")
