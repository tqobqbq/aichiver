from __future__ import annotations


def assert_audit_count_conservation(audit: dict[str, object]) -> None:
    assert audit["violation_count"] == sum(audit["category_counts"].values())
    assert audit["violation_count"] == sum(audit["detector_counts"].values())
    assert audit["checked_sources"] == sum(audit["source_class_counts"].values())
