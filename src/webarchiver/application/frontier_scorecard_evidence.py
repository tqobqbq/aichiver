from __future__ import annotations


def evidence_coverage(counts: dict[str, int]) -> dict[str, object]:
    attempts = int(counts.get("attempts") or 0)
    matchable_attempts = int(counts.get("search_index_matchable_attempts") or 0)
    return {
        "profile": "frontier-strategy-scorecard-evidence-coverage-v1",
        "discovery": _coverage_item(
            covered=int(counts.get("discovery_evidence_attempts") or 0),
            denominator=attempts,
            denominator_name="attempts",
        ),
        "saved_information": _coverage_item(
            covered=int(counts.get("saved_information_summary_attempts") or 0),
            denominator=attempts,
            denominator_name="attempts",
        ),
        "search_index_matchable": _coverage_item(
            covered=matchable_attempts,
            denominator=attempts,
            denominator_name="attempts",
        ),
        "search_index_quality_evidence": _coverage_item(
            covered=int(counts.get("search_index_quality_evidence_hits") or 0),
            denominator=matchable_attempts,
            denominator_name="search_index_matchable_attempts",
        ),
    }


def evidence_gaps(evidence_coverage: dict[str, object]) -> list[dict[str, object]]:
    reasons = {
        "discovery": "missing_discovery_evidence",
        "saved_information": "missing_saved_information_summary",
        "search_index_matchable": "missing_capture_search_index_key",
        "search_index_quality_evidence": "missing_search_index_quality_evidence",
    }
    gaps: list[dict[str, object]] = []
    for evidence in ("discovery", "saved_information", "search_index_matchable", "search_index_quality_evidence"):
        item = evidence_coverage.get(evidence)
        if not isinstance(item, dict):
            continue
        missing_attempts = int(item.get("missing_attempts") or 0)
        if missing_attempts <= 0:
            continue
        gaps.append(
            {
                "evidence": evidence,
                "reason": reasons[evidence],
                "missing_attempts": missing_attempts,
                "coverage_rate": item.get("coverage_rate"),
                "denominator": item.get("denominator"),
            }
        )
    return gaps


def _coverage_item(*, covered: int, denominator: int, denominator_name: str) -> dict[str, object]:
    covered = max(0, covered)
    denominator = max(0, denominator)
    return {
        "covered_attempts": covered,
        "missing_attempts": max(0, denominator - covered),
        "coverage_rate": _rate(covered, denominator),
        "denominator": denominator_name,
    }


def _rate(numerator: int, denominator: int) -> float:
    if denominator <= 0:
        return 0.0
    return round(numerator / denominator, 4)
