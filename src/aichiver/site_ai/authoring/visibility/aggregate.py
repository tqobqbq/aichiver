"""Value-free model-visibility audit aggregation and normalization."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping

from .models import (
    MODEL_VISIBILITY_AUDIT_PROFILE,
    MODEL_VISIBILITY_CATEGORIES,
    MODEL_VISIBILITY_DETECTORS,
    MODEL_VISIBILITY_SOURCE_CLASSES,
    _MAX_REPORTED_COUNT,
)


class ModelVisibleLeakageError(RuntimeError):
    """A model boundary contained forbidden material; message is value-free."""

    def __init__(self, source: str, audit: Mapping[str, object]) -> None:
        self.source = _safe_source(source)
        self.audit = _audit_copy(audit)
        categories = self.audit.get("category_counts")
        category_names = (
            ",".join(sorted(str(key) for key in categories))
            if isinstance(categories, Mapping)
            else "unknown"
        )
        super().__init__(
            "model-visible leakage gate failed: "
            f"source={self.source}; categories={category_names}"
        )


def merge_model_visibility_audits(
    *audits: Mapping[str, object],
) -> dict[str, object]:
    counts: Counter[str] = Counter()
    detector_counts: Counter[str] = Counter()
    source_class_counts: Counter[str] = Counter()
    checked_chars = 0
    checked_sources = 0
    for audit in audits:
        normalized = _audit_copy(audit)
        counts.update(_category_counts(normalized))
        detector_counts.update(_detector_counts(normalized))
        source_class_counts.update(_source_class_counts(normalized))
        checked_chars += _non_negative_int(normalized.get("checked_chars"))
        checked_sources += _non_negative_int(normalized.get("checked_sources"))
    return _audit_from_counts(
        counts,
        detector_counts=detector_counts,
        source_class_counts=source_class_counts,
        checked_chars=checked_chars,
        checked_sources=checked_sources,
    )


def _category_counts(audit: Mapping[str, object]) -> Counter[str]:
    raw = audit.get("category_counts")
    if not isinstance(raw, Mapping):
        return Counter()
    return Counter(
        {
            str(category): min(_MAX_REPORTED_COUNT, _non_negative_int(count))
            for category, count in raw.items()
            if str(category) in MODEL_VISIBILITY_CATEGORIES
            and _non_negative_int(count) > 0
        }
    )


def _detector_counts(audit: Mapping[str, object]) -> Counter[str]:
    raw = audit.get("detector_counts")
    if not isinstance(raw, Mapping):
        return Counter()
    return Counter(
        {
            str(detector): min(_MAX_REPORTED_COUNT, _non_negative_int(count))
            for detector, count in raw.items()
            if str(detector) in MODEL_VISIBILITY_DETECTORS
            and _non_negative_int(count) > 0
        }
    )


def _source_class_counts(audit: Mapping[str, object]) -> Counter[str]:
    raw = audit.get("source_class_counts")
    if not isinstance(raw, Mapping):
        return Counter()
    return Counter(
        {
            str(source_class): _non_negative_int(count)
            for source_class, count in raw.items()
            if str(source_class) in MODEL_VISIBILITY_SOURCE_CLASSES
            and _non_negative_int(count) > 0
        }
    )


def _bounded_diagnostic_counts(
    counts: Mapping[str, int],
    *,
    allowed_names: frozenset[str],
) -> dict[str, int]:
    """Return only fixed diagnostic names with one shared count ceiling."""

    remaining = _MAX_REPORTED_COUNT
    normalized: dict[str, int] = {}
    for name, count in sorted(counts.items()):
        if name not in allowed_names or remaining <= 0:
            continue
        bounded = min(remaining, _non_negative_int(count))
        if bounded:
            normalized[name] = bounded
            remaining -= bounded
    return normalized


def _audit_from_counts(
    counts: Mapping[str, int],
    *,
    detector_counts: Mapping[str, int] | None = None,
    source_class_counts: Mapping[str, int] | None = None,
    checked_chars: int,
    checked_sources: int,
) -> dict[str, object]:
    normalized = _bounded_diagnostic_counts(
        counts,
        allowed_names=MODEL_VISIBILITY_CATEGORIES,
    )
    violation_count = sum(normalized.values())
    if detector_counts is None:
        scan_unavailable = normalized.get("scan_unavailable", 0)
        normalized_detectors = {
            **({"scan_unavailable": scan_unavailable} if scan_unavailable else {}),
            **(
                {"unclassified": violation_count - scan_unavailable}
                if violation_count > scan_unavailable
                else {}
            ),
        }
    else:
        normalized_detectors = _bounded_diagnostic_counts(
            detector_counts,
            allowed_names=MODEL_VISIBILITY_DETECTORS,
        )
        # Audit mappings created before v2, hand-built contextual audits, or a
        # malformed future producer cannot create inconsistent telemetry. Keep
        # the security categories authoritative and collapse only diagnostics
        # to one fixed, value-free label.
        if sum(normalized_detectors.values()) != violation_count:
            normalized_detectors = (
                {"unclassified": violation_count} if violation_count else {}
            )

    normalized_checked_sources = max(0, int(checked_sources))
    if source_class_counts is None:
        normalized_source_classes = (
            {"unclassified": normalized_checked_sources}
            if normalized_checked_sources
            else {}
        )
    else:
        normalized_source_classes = {
            source_class: _non_negative_int(count)
            for source_class, count in sorted(source_class_counts.items())
            if source_class in MODEL_VISIBILITY_SOURCE_CLASSES
            and _non_negative_int(count) > 0
        }
        if sum(normalized_source_classes.values()) != normalized_checked_sources:
            normalized_source_classes = (
                {"unclassified": normalized_checked_sources}
                if normalized_checked_sources
                else {}
            )
    return {
        "profile": MODEL_VISIBILITY_AUDIT_PROFILE,
        "passed": not normalized,
        "violation_count": violation_count,
        "category_counts": normalized,
        "detector_counts": normalized_detectors,
        "source_class_counts": normalized_source_classes,
        "checked_sources": normalized_checked_sources,
        "checked_chars": max(0, int(checked_chars)),
    }


def _audit_copy(audit: Mapping[str, object]) -> dict[str, object]:
    detectors = (
        _detector_counts(audit)
        if isinstance(audit.get("detector_counts"), Mapping)
        else None
    )
    source_classes = (
        _source_class_counts(audit)
        if isinstance(audit.get("source_class_counts"), Mapping)
        else None
    )
    return _audit_from_counts(
        _category_counts(audit),
        detector_counts=detectors,
        source_class_counts=source_classes,
        checked_chars=_non_negative_int(audit.get("checked_chars")),
        checked_sources=_non_negative_int(audit.get("checked_sources")),
    )


def _non_negative_int(value: object) -> int:
    return (
        int(value)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0
        else 0
    )


def _safe_source(value: object) -> str:
    source = str(value or "boundary").strip().casefold().replace("-", "_")
    return (
        source
        if source.replace("_", "").isalnum() and len(source) <= 48
        else "boundary"
    )
