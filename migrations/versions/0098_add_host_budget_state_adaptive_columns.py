"""Add adaptive_delay_ms and target_latency_ms to host_budget_states.

Schema drift fix discovered while bringing up the G2 frontier loop:
the ORM model declared these two columns but no migration added them,
so any ORM SELECT against host_budget_states failed and aborted the
transaction inside FrontierRunner.run_next.
"""

import sqlalchemy as sa
from alembic import op


revision = "0098_add_host_budget_state_adaptive_columns"
down_revision = "0097_add_artifact_storage_cost_allocation_rules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "host_budget_states",
        sa.Column("adaptive_delay_ms", sa.Integer(), nullable=True),
    )
    op.add_column(
        "host_budget_states",
        sa.Column("target_latency_ms", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("host_budget_states", "target_latency_ms")
    op.drop_column("host_budget_states", "adaptive_delay_ms")
