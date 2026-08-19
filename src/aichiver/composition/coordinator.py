from __future__ import annotations

from aichiver.application.execution.coordination.leadership import PostgresCoordinatorLeadership
from aichiver.composition.execution import ProductionExecutionRuntime
from aichiver.composition.execution_bootstrap import build_execution_runtime
from aichiver.db.session import DirectSessionLocal


def build_coordinator_runtime() -> ProductionExecutionRuntime:
    """Build execution with the process-wide coordinator leadership lease."""

    leadership = PostgresCoordinatorLeadership.acquire(DirectSessionLocal)
    try:
        return build_execution_runtime(coordinator_leadership=leadership)
    except BaseException as failure:
        try:
            leadership.close()
        except BaseException as close_failure:
            failure.add_note(
                "coordinator leadership cleanup after composition failure also "
                f"failed: {type(close_failure).__name__}"
            )
        raise


__all__ = ["build_coordinator_runtime"]
