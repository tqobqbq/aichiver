from __future__ import annotations

from collections import Counter
from typing import Any


PROFILE = "heritrix-inspired-frontier-scope-profile-v1"


def scope_profile(
    projected: list[Any],
    *,
    limit: int,
    truncated: bool,
) -> dict[str, object]:
    scope_decision_counts: Counter[str] = Counter()
    scope_rule_counts: Counter[str] = Counter()
    suppression_hint_counts: Counter[str] = Counter()
    reason_tag_counts: Counter[str] = Counter()
    for item in projected:
        hints = getattr(item, "hints", None)
        scope_decision_counts[_scope_decision(item)] += 1
        for rule_name in _scope_rule_names(item):
            scope_rule_counts[rule_name] += 1
        suppression_hint = getattr(hints, "suppression_hint", None)
        if suppression_hint is not None:
            suppression_hint_counts[str(suppression_hint)] += 1
        for reason_tag in getattr(hints, "reason_tags", ()) or ():
            reason_tag_counts[str(reason_tag)] += 1
    return {
        "profile": PROFILE,
        "source": "runtime_frontier_projection",
        "input_limit": limit,
        "input_count": len(projected),
        "input_truncated": truncated,
        "scope_model": "bounded_runtime_projection_scope_review",
        "scope_decision_counts": dict(sorted(scope_decision_counts.items())),
        "scope_rule_profiles": _counter_profiles(scope_rule_counts, label="rule", limit=10),
        "scope_rule_profile_limit": 10,
        "scope_rule_profile_count": min(len(scope_rule_counts), 10),
        "scope_rule_profile_total_count": len(scope_rule_counts),
        "scope_rule_profile_truncated": len(scope_rule_counts) > 10,
        "suppression_hint_profiles": _counter_profiles(suppression_hint_counts, label="suppression_hint", limit=10),
        "reason_tag_profiles": _counter_profiles(reason_tag_counts, label="reason_tag", limit=10),
        "scope_policy": {
            "reference": "heritrix_decide_rules_and_sheets",
            "decide_rule_vocabulary": ["ACCEPT", "REJECT", "PASS"],
            "site_specific_overlay": "future_surt_domain_path_sheet_policy",
            "raw_urls_returned": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_projection_only",
            "not_heritrix_bdb_frontier",
            "not_scope_enforcement",
            "not_site_specific_sheet_runtime",
            "raw_urls_not_returned",
        ],
    }


def _scope_decision(item: Any) -> str:
    status = str(getattr(item, "status", None) or "unknown")
    hints = getattr(item, "hints", None)
    if _is_executable_projection(item):
        return "in_scope_ready"
    if getattr(hints, "suppression_hint", None) is not None or status == "suppressed":
        return "out_of_scope"
    if status in {"captured", "failed", "retired"}:
        return "terminal"
    if not bool(getattr(item, "eligible_by_domain", False)) or getattr(item, "next_eligible_at", None) is not None or status == "blocked":
        return "in_scope_waiting"
    return "unknown"


def _scope_rule_names(item: Any) -> list[str]:
    status = str(getattr(item, "status", None) or "unknown")
    hints = getattr(item, "hints", None)
    rules: list[str] = [f"status:{_decision_rule_status_decision(status)}"]
    rules.append("domain:passed" if bool(getattr(item, "eligible_by_domain", False)) else "domain:blocked")
    suppression_hint = getattr(hints, "suppression_hint", None)
    if suppression_hint is None:
        rules.append("suppression:passed")
    else:
        rules.append(f"suppression:{suppression_hint}")
    rules.append("time:waiting" if getattr(item, "next_eligible_at", None) is not None else "time:passed")
    return rules


def _decision_rule_status_decision(status: str) -> str:
    if status in {"queued", "retry", "revisit"}:
        return "selectable_status"
    if status == "blocked":
        return "blocked_status"
    if status == "suppressed":
        return "suppressed_status"
    if status in {"captured", "failed", "retired"}:
        return "terminal_status"
    return "unknown_status"


def _is_executable_projection(item: Any) -> bool:
    status = str(getattr(item, "status", None) or "unknown")
    hints = getattr(item, "hints", None)
    return (
        status in {"queued", "retry", "revisit"}
        and bool(getattr(item, "eligible_by_domain", False))
        and getattr(item, "next_eligible_at", None) is None
        and getattr(hints, "suppression_hint", None) is None
    )


def _counter_profiles(counter: Counter[str], *, label: str, limit: int) -> list[dict[str, object]]:
    return [
        {label: key, "candidate_count": counter[key]}
        for key in sorted(counter, key=lambda key: (-counter[key], key))[:limit]
    ]
