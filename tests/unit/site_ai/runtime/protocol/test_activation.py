from __future__ import annotations

import pytest

from aichiver.db.enums import LlmOperation
from aichiver.site_ai.runtime.protocol.activation import (
    REVIEWABLE_OPERATIONS,
    activation_baseline_matches_operation,
)


def test_reviewable_operations_are_exactly_the_activation_operations() -> None:
    assert REVIEWABLE_OPERATIONS == {
        LlmOperation.CREATE,
        LlmOperation.REUSE,
        LlmOperation.CHANGE,
        LlmOperation.REPAIR,
    }


@pytest.mark.parametrize("operation", (LlmOperation.CREATE, LlmOperation.REUSE))
def test_new_target_activation_requires_a_distinct_current_package(
    operation: LlmOperation,
) -> None:
    assert activation_baseline_matches_operation(operation, 8, 3) is True
    assert activation_baseline_matches_operation(operation, 8, 8) is False


@pytest.mark.parametrize("operation", (LlmOperation.CHANGE, LlmOperation.REPAIR))
def test_in_place_activation_requires_the_target_as_current_package(
    operation: LlmOperation,
) -> None:
    assert activation_baseline_matches_operation(operation, 8, 8) is True
    assert activation_baseline_matches_operation(operation, 8, 3) is False


@pytest.mark.parametrize("operation", (LlmOperation.SELECT, LlmOperation.DELETE))
def test_non_activation_operations_never_match_a_baseline(
    operation: LlmOperation,
) -> None:
    assert activation_baseline_matches_operation(operation, 8, 8) is False
    assert activation_baseline_matches_operation(operation, 8, 3) is False
