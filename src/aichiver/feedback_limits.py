"""Shared bounds for one-hop value aggregation and frozen child evidence."""

MAX_AGGREGATE_TOP_K = 64
# Correcting one selected child for an arbitrary value requires the best K
# non-selected values as well as the selected slot itself.
MAX_FROZEN_CHILD_VALUES = MAX_AGGREGATE_TOP_K + 1


__all__ = [
    "MAX_AGGREGATE_TOP_K",
    "MAX_FROZEN_CHILD_VALUES",
]
