"""Pure activation identity contract shared by workflow and runtime."""

from __future__ import annotations

from typing import Final

from aichiver.db.enums import LlmOperation


REVIEWABLE_OPERATIONS: Final = frozenset(
    {
        LlmOperation.CREATE,
        LlmOperation.REUSE,
        LlmOperation.CHANGE,
        LlmOperation.REPAIR,
    }
)


def activation_baseline_matches_operation(
    operation: LlmOperation,
    target_package_id: int,
    expected_current_package_id: int,
) -> bool:
    """Return whether an activation baseline has the operation's identity shape."""

    if operation in {LlmOperation.CREATE, LlmOperation.REUSE}:
        return expected_current_package_id != target_package_id
    if operation in {LlmOperation.CHANGE, LlmOperation.REPAIR}:
        return expected_current_package_id == target_package_id
    return False


__all__ = [
    "REVIEWABLE_OPERATIONS",
    "activation_baseline_matches_operation",
]
