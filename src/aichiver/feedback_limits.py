"""Plane-neutral hard bounds for value aggregation and feedback transport.

These are resource-safety limits, not rollout policy defaults. Configuration,
coordinator state, worker RPC, and private result frames must accept the same
domain so every successfully loaded policy is executable.
"""

MAX_AGGREGATE_TOP_K = 64
# Correcting one selected child for an arbitrary value requires the best K
# non-selected values as well as the selected slot itself.
MAX_FROZEN_CHILD_VALUES = MAX_AGGREGATE_TOP_K + 1
MAX_FAST_FEEDBACK_LANE_CAPACITY = 4_096
MAX_FAST_FEEDBACK_BURST = 256


__all__ = [
    "MAX_AGGREGATE_TOP_K",
    "MAX_FAST_FEEDBACK_BURST",
    "MAX_FAST_FEEDBACK_LANE_CAPACITY",
    "MAX_FROZEN_CHILD_VALUES",
]
