from __future__ import annotations

from webarchiver.script_runtime.result_envelope import project_capture_result


def capture_result_evidence(
    result: dict | None,
    *,
    trusted_saved_record_count: int | None = None,
) -> dict[str, object]:
    if not isinstance(result, dict):
        return {}
    projected = project_capture_result(
        result,
        trusted_saved_record_count=trusted_saved_record_count,
    )
    evidence: dict[str, object] = {}
    for key in (
        "page_topic_score",
        "content_type",
        "is_html_capture",
        "page_quality",
        "relevant_child_count",
        "escalation",
        "site_ai",
    ):
        if key in projected:
            evidence[key] = projected[key]
    discovered_count = projected.get("discovered_count")
    if not isinstance(discovered_count, int) or isinstance(discovered_count, bool):
        discovered_count = None
    summary = dict(projected.get("saved_information_summary") or {})
    if discovered_count is not None:
        evidence["discovered_count"] = discovered_count
    if summary:
        evidence["saved_information_summary"] = summary
    fanout_summary = _discovery_fanout_summary(
        discovered_count=discovered_count,
        saved_summary=summary,
    )
    if fanout_summary is not None:
        evidence["discovery_fanout_summary"] = fanout_summary
    return evidence


def _discovery_fanout_summary(
    *,
    discovered_count: int | None,
    saved_summary: dict[str, object],
) -> dict[str, object] | None:
    if discovered_count is None:
        return None
    preview_count = saved_summary.get("discovered_preview_count", 0)
    if not isinstance(preview_count, int) or isinstance(preview_count, bool):
        preview_count = 0
    return {
        "profile": "irlbot-inspired-discovery-fanout-v1",
        "source": "capture_result_discovery_evidence",
        "discovered_count": discovered_count,
        "preview_count": preview_count,
        "preview_truncated": preview_count < discovered_count,
        "fanout_bucket": discovery_fanout_bucket(discovered_count),
        "raw_url_list_persisted": False,
        "limitations": [
            "count_only",
            "not_spam_classifier",
            "not_execution_control_state",
        ],
    }


def discovery_fanout_bucket(discovered_count: int) -> str:
    if discovered_count >= 1000:
        return "very_high"
    if discovered_count >= 100:
        return "high"
    if discovered_count >= 10:
        return "medium"
    if discovered_count > 0:
        return "low"
    return "none"
