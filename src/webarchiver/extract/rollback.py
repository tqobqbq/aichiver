from __future__ import annotations


def should_rollback(consecutive_failures: int, empty_field_ratio: float, failure_threshold: int = 3) -> bool:
    return consecutive_failures >= failure_threshold or empty_field_ratio >= 0.8
