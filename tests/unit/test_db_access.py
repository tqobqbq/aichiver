from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.db.access import ProjectDatabaseRuntime


def _runtime() -> tuple[ProjectDatabaseRuntime, MagicMock]:
    lease = MagicMock()
    lease.assert_held = MagicMock()
    backend = MagicMock()
    backend.acquire_bootstrap_exclusive.return_value = lease
    quarantine = SimpleNamespace(
        poisoned=False,
        poison_and_hold=MagicMock(),
        poison=MagicMock(),
    )
    runtime = ProjectDatabaseRuntime(
        execution=MagicMock(),
        gate_backend=backend,
        quarantine=quarantine,
        control_engine=MagicMock(),
    )
    return runtime, lease


def test_successful_maintenance_recovers_execution_latch_by_default() -> None:
    runtime, lease = _runtime()

    with runtime.maintenance_scope() as scope:
        assert scope.can_execute is True

    lease.recover_latch.assert_called_once_with()
    lease.release.assert_called_once_with()


def test_successful_unbootstrapped_maintenance_leaves_execution_latch_closed() -> None:
    runtime, lease = _runtime()

    with runtime.maintenance_scope(recover_on_success=False) as scope:
        assert scope.can_execute is True

    lease.recover_latch.assert_not_called()
    lease.release.assert_called_once_with()
