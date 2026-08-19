from __future__ import annotations

import pytest

from aichiver.site_ai.runtime.protocol.results import (
    ActivationPrepareCommitted,
    PeriodicResult,
    ValidationRolledBack,
)


def test_marker_results_are_value_objects() -> None:
    assert ActivationPrepareCommitted() == ActivationPrepareCommitted()
    assert ValidationRolledBack() == ValidationRolledBack()


def test_periodic_result_accepts_only_wire_outcomes() -> None:
    assert PeriodicResult("committed").outcome == "committed"
    assert PeriodicResult("stale").outcome == "stale"
    with pytest.raises(ValueError, match="unsupported periodic outcome"):
        PeriodicResult("failed")  # type: ignore[arg-type]
