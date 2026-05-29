from __future__ import annotations

from collections import Counter
from typing import Any


PROFILE = "bubing-heritrix-inspired-frontier-crawl-trap-pressure-profile-v1"
PATH_CLASSES = frozenset({"calendar", "print", "query_trap", "search"})
SUPPRESSION_HINTS = frozenset({"calendar-trap", "print-trap", "query-trap", "search-results"})
REASON_TAGS = frozenset({"calendar-trap", "print", "print-trap", "query-search", "query-trap", "search"})


def pressure_profile(
    projected: list[Any],
    *,
    limit: int,
    projection_truncated: bool,
) -> dict[str, object]:
    trap_candidate_count = 0
    trap_signal_counts: Counter[str] = Counter()
    trap_reason_tag_counts: Counter[str] = Counter()
    trap_suppression_hint_counts: Counter[str] = Counter()
    trap_path_class_counts: Counter[str] = Counter()
    path_class_counts: Counter[str] = Counter()
    for item in projected:
        hints = getattr(item, "hints", None)
        path_class = str(getattr(hints, "path_class", None) or "unknown")
        path_class_counts[path_class] += 1
        trap_signals = _trap_signals(item)
        if not trap_signals:
            continue
        trap_candidate_count += 1
        trap_path_class_counts[path_class] += 1
        trap_signal_counts.update(trap_signals)
        suppression_hint = getattr(hints, "suppression_hint", None)
        if suppression_hint is not None:
            trap_suppression_hint_counts[str(suppression_hint)] += 1
        for reason_tag in getattr(hints, "reason_tags", ()) or ():
            tag = str(reason_tag)
            if tag in REASON_TAGS:
                trap_reason_tag_counts[tag] += 1

    return {
        "profile": PROFILE,
        "source": "runtime_frontier_projection",
        "candidate_limit": limit,
        "sampled_candidate_count": len(projected),
        "sample_truncated": projection_truncated,
        "trap_candidate_count": trap_candidate_count,
        "non_trap_candidate_count": len(projected) - trap_candidate_count,
        "trap_candidate_rate": round(trap_candidate_count / len(projected), 4) if projected else 0.0,
        "path_class_profiles": _counter_profiles(path_class_counts, label="path_class", limit=10),
        "trap_path_class_profiles": _counter_profiles(trap_path_class_counts, label="path_class", limit=10),
        "trap_signal_profiles": _counter_profiles(trap_signal_counts, label="trap_signal", limit=10),
        "trap_reason_tag_profiles": _counter_profiles(trap_reason_tag_counts, label="reason_tag", limit=10),
        "trap_suppression_hint_profiles": _counter_profiles(
            trap_suppression_hint_counts,
            label="suppression_hint",
            limit=10,
        ),
        "trap_policy": {
            "reference": "bubing_crawl_trap_resistance_and_heritrix_scope_review",
            "classification_boundary": "crawl_trap_evidence_not_topic_negative_label",
            "path_classes": sorted(PATH_CLASSES),
            "suppression_hints": sorted(SUPPRESSION_HINTS),
            "reason_tags": sorted(REASON_TAGS),
            "raw_urls_returned": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_projection_only",
            "not_full_frontier_queue",
            "not_trap_classifier_training",
            "not_topic_relevance_label",
            "not_auto_suppression_update",
            "raw_urls_not_returned",
        ],
    }


def _trap_signals(item: Any) -> tuple[str, ...]:
    signals: list[str] = []
    hints = getattr(item, "hints", None)
    path_class = str(getattr(hints, "path_class", "") or "")
    if path_class in PATH_CLASSES:
        signals.append(f"path_class:{path_class}")
    suppression_hint = getattr(hints, "suppression_hint", None)
    if suppression_hint is not None and str(suppression_hint) in SUPPRESSION_HINTS:
        signals.append(f"suppression:{suppression_hint}")
    for reason_tag in getattr(hints, "reason_tags", ()) or ():
        tag = str(reason_tag)
        if tag in REASON_TAGS:
            signals.append(f"reason:{tag}")
    return tuple(dict.fromkeys(signals))


def _counter_profiles(counter: Counter[str], *, label: str, limit: int) -> list[dict[str, object]]:
    rows = sorted(counter.items(), key=lambda item: (-item[1], item[0]))[:limit]
    return [{label: key, "candidate_count": count} for key, count in rows]
