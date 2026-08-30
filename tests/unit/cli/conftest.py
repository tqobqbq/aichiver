from __future__ import annotations

import pytest

from aichiver.execution_gates.gates import (
    ExecutionGateQuarantine,
)

from aichiver.execution_gates.admission import ExecutionGateController
from tests.unit.execution_gates.support import InProcessGateBackend


class _TestProjectDatabaseRuntime:
    def __init__(self) -> None:
        quarantine = ExecutionGateQuarantine()
        self.execution = ExecutionGateController(
            InProcessGateBackend(),
            quarantine=quarantine,
        )

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> None:
        return None


@pytest.fixture(autouse=True)
def _project_database_gate(monkeypatch) -> None:
    monkeypatch.setattr(
        "aichiver.main.build_project_database_runtime",
        _TestProjectDatabaseRuntime,
    )
