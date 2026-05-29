from __future__ import annotations

from typing import Any

from webarchiver.application import frontier_saved_information_scorecard


def scorecard_counts(
    attempts: list[Any],
    *,
    search_index_document_counts: dict[tuple[str, int], int] | None = None,
    readable_search_index_document_counts: dict[tuple[str, int], int] | None = None,
    low_noise_search_index_document_counts: dict[tuple[str, int], int] | None = None,
    quality_evidence_search_index_document_counts: dict[tuple[str, int], int] | None = None,
) -> dict[str, int]:
    captured = sum(1 for attempt in attempts if getattr(attempt, "status", None) == "captured")
    failed = sum(1 for attempt in attempts if getattr(attempt, "status", None) == "failed")
    discovered_counts = [frontier_saved_information_scorecard.discovered_count(attempt) for attempt in attempts]
    saved_record_counts = [frontier_saved_information_scorecard.saved_record_count(attempt) for attempt in attempts]
    structured_field_counts = [
        frontier_saved_information_scorecard.structured_field_count(attempt) for attempt in attempts
    ]
    saved_identity_digest_counts = [
        frontier_saved_information_scorecard.saved_identity_digest_count(attempt) for attempt in attempts
    ]
    search_index_document_counts = search_index_document_counts or {}
    readable_search_index_document_counts = readable_search_index_document_counts or {}
    low_noise_search_index_document_counts = low_noise_search_index_document_counts or {}
    quality_evidence_search_index_document_counts = quality_evidence_search_index_document_counts or {}
    indexed_document_counts = [
        search_index_document_count(attempt, search_index_document_counts)
        for attempt in attempts
    ]
    readable_indexed_document_counts = [
        search_index_document_count(attempt, readable_search_index_document_counts)
        for attempt in attempts
    ]
    low_noise_indexed_document_counts = [
        search_index_document_count(attempt, low_noise_search_index_document_counts)
        for attempt in attempts
    ]
    quality_evidence_indexed_document_counts = [
        search_index_document_count(attempt, quality_evidence_search_index_document_counts)
        for attempt in attempts
    ]
    return {
        "attempts": len(attempts),
        "labeled_outcomes": captured + failed,
        "captured": captured,
        "failed": failed,
        "host_budget_blocked": sum(1 for attempt in attempts if attempt_host_budget_blocked(attempt)),
        "duplicate_suppressed": sum(1 for attempt in attempts if attempt_duplicate_suppressed(attempt)),
        "topic_hits": sum(1 for attempt in attempts if int(getattr(attempt, "selected_topic_score", None) or 0) > 0),
        "discovery_evidence_attempts": sum(
            1 for attempt in attempts if frontier_saved_information_scorecard.has_discovery_evidence(attempt)
        ),
        "discovery_hits": sum(1 for count in discovered_counts if count > 0),
        "discovered_urls": sum(discovered_counts),
        "saved_information_summary_attempts": sum(
            1 for attempt in attempts if frontier_saved_information_scorecard.has_saved_information_summary(attempt)
        ),
        "saved_information_hits": sum(
            1
            for saved_records, structured_fields in zip(saved_record_counts, structured_field_counts)
            if saved_records > 0 or structured_fields > 0
        ),
        "saved_records": sum(saved_record_counts),
        "structured_fields": sum(structured_field_counts),
        "saved_identity_evidence_attempts": sum(
            1 for attempt in attempts if frontier_saved_information_scorecard.has_saved_identity_evidence(attempt)
        ),
        "saved_identity_digests": sum(saved_identity_digest_counts),
        "search_index_matchable_attempts": sum(
            1 for attempt in attempts if capture_key_for_attempt(attempt) is not None
        ),
        "search_index_hits": sum(1 for count in indexed_document_counts if count > 0),
        "search_index_documents": sum(indexed_document_counts),
        "readable_search_index_hits": sum(1 for count in readable_indexed_document_counts if count > 0),
        "readable_search_index_documents": sum(readable_indexed_document_counts),
        "low_noise_search_index_hits": sum(1 for count in low_noise_indexed_document_counts if count > 0),
        "low_noise_search_index_documents": sum(low_noise_indexed_document_counts),
        "search_index_quality_evidence_hits": sum(
            1 for count in quality_evidence_indexed_document_counts if count > 0
        ),
        "search_index_quality_evidence_documents": sum(quality_evidence_indexed_document_counts),
    }


def scorecard_metrics(
    attempts: list[Any],
    counts: dict[str, int],
    policy: dict[str, object],
    *,
    search_index_document_counts: dict[tuple[str, int], int] | None = None,
    readable_search_index_document_counts: dict[tuple[str, int], int] | None = None,
    low_noise_search_index_document_counts: dict[tuple[str, int], int] | None = None,
) -> dict[str, float]:
    metrics: dict[str, float] = {}
    attempt_count = counts["attempts"]
    for metric in policy["metrics"]:
        if metric == "topic_hit_rate":
            metrics[metric] = rate(counts["topic_hits"], attempt_count)
        elif metric == "capture_success_rate":
            metrics[metric] = rate(counts["captured"], attempt_count)
        elif metric == "mean_selected_priority":
            metrics[metric] = mean([int(getattr(attempt, "selected_priority", None) or 0) for attempt in attempts])
        elif metric == "host_budget_block_rate":
            metrics[metric] = rate(counts["host_budget_blocked"], attempt_count)
        elif metric == "duplicate_suppression_rate":
            metrics[metric] = rate(counts["duplicate_suppressed"], attempt_count)
        elif metric == "discovery_hit_rate":
            metrics[metric] = rate(counts["discovery_hits"], attempt_count)
        elif metric == "mean_discovered_url_count":
            metrics[metric] = mean(
                [frontier_saved_information_scorecard.discovered_count(attempt) for attempt in attempts]
            )
        elif metric == "saved_information_hit_rate":
            metrics[metric] = rate(counts["saved_information_hits"], attempt_count)
        elif metric == "mean_saved_record_count":
            metrics[metric] = mean(
                [frontier_saved_information_scorecard.saved_record_count(attempt) for attempt in attempts]
            )
        elif metric == "mean_structured_field_count":
            metrics[metric] = mean(
                [frontier_saved_information_scorecard.structured_field_count(attempt) for attempt in attempts]
            )
        elif metric == "saved_identity_evidence_hit_rate":
            metrics[metric] = rate(
                counts["saved_identity_evidence_attempts"],
                attempt_count,
            )
        elif metric == "mean_saved_identity_digest_count":
            metrics[metric] = mean(
                [frontier_saved_information_scorecard.saved_identity_digest_count(attempt) for attempt in attempts]
            )
        elif metric == "search_index_hit_rate":
            metrics[metric] = rate(counts["search_index_hits"], attempt_count)
        elif metric == "mean_search_index_document_count":
            metrics[metric] = mean_search_index_document_count(
                attempts,
                search_index_document_counts,
            )
        elif metric == "readable_search_index_hit_rate":
            metrics[metric] = rate(
                counts["readable_search_index_hits"],
                attempt_count,
            )
        elif metric == "mean_readable_search_index_document_count":
            metrics[metric] = mean_search_index_document_count(
                attempts,
                readable_search_index_document_counts,
            )
        elif metric == "low_noise_search_index_hit_rate":
            metrics[metric] = rate(
                counts["low_noise_search_index_hits"],
                attempt_count,
            )
        elif metric == "mean_low_noise_search_index_document_count":
            metrics[metric] = mean_search_index_document_count(
                attempts,
                low_noise_search_index_document_counts,
            )
    return metrics


def attempt_host_budget_blocked(attempt: Any) -> bool:
    snapshot = getattr(attempt, "host_budget_snapshot_json", None)
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    return snapshot.get("eligible_by_domain") is False


def attempt_duplicate_suppressed(attempt: Any) -> bool:
    result = getattr(attempt, "result_json", None)
    result = result if isinstance(result, dict) else {}
    return result.get("duplicate_of_frontier_id") is not None


def search_index_document_counts(
    rows: list[Any],
    capture_keys: set[tuple[str, int]],
    *,
    predicate: Any | None = None,
) -> dict[tuple[str, int], int]:
    counts: dict[tuple[str, int], int] = {}
    for row in rows:
        kind = getattr(row, "capture_kind", None)
        capture_id = getattr(row, "capture_id", None)
        if not isinstance(kind, str) or not isinstance(capture_id, int):
            continue
        key = (kind, capture_id)
        if key not in capture_keys:
            continue
        if predicate is not None and not predicate(row):
            continue
        counts[key] = counts.get(key, 0) + 1
    return counts


def search_document_has_readability_signal(row: Any) -> bool:
    readability_signal = _search_document_readability_signal(row)
    return isinstance(readability_signal, dict)


def search_document_probably_readable(row: Any) -> bool:
    readability_signal = _search_document_readability_signal(row)
    return isinstance(readability_signal, dict) and readability_signal.get("is_probably_readable") is True


def search_document_low_noise(row: Any, *, template_noise_ratio_max: float = 0.25) -> bool:
    readability_signal = _search_document_readability_signal(row)
    if not isinstance(readability_signal, dict):
        return False
    template_noise_ratio = readability_signal.get("template_noise_ratio")
    if isinstance(template_noise_ratio, bool):
        return False
    try:
        return float(template_noise_ratio) <= template_noise_ratio_max
    except (TypeError, ValueError):
        return False


def search_index_document_count(
    attempt: Any,
    search_index_document_counts: dict[tuple[str, int], int] | None = None,
) -> int:
    capture_key = capture_key_for_attempt(attempt)
    if capture_key is None:
        return 0
    return max(0, int((search_index_document_counts or {}).get(capture_key, 0)))


def capture_key_for_attempt(attempt: Any) -> tuple[str, int] | None:
    result = getattr(attempt, "result_json", None)
    if not isinstance(result, dict):
        result = {}
    capture_kind = result.get("capture_kind")
    capture_id = result.get("capture_id")
    if not isinstance(capture_kind, str) or not capture_kind:
        return None
    if isinstance(capture_id, bool):
        return None
    try:
        parsed_capture_id = int(capture_id)
    except (TypeError, ValueError):
        return None
    if parsed_capture_id <= 0:
        return None
    return capture_kind, parsed_capture_id


def mean_search_index_document_count(
    attempts: list[Any],
    search_index_document_counts: dict[tuple[str, int], int] | None,
) -> float:
    return mean([search_index_document_count(attempt, search_index_document_counts) for attempt in attempts])


def rate(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)


def mean(values: list[int]) -> float:
    if not values:
        return 0.0
    return round(sum(values) / len(values), 4)


def _search_document_readability_signal(row: Any) -> object:
    fields = getattr(row, "indexed_fields_json", None)
    if not isinstance(fields, dict):
        return None
    readable_text_extraction = fields.get("readable_text_extraction")
    if not isinstance(readable_text_extraction, dict):
        return None
    return readable_text_extraction.get("readability_signal")
