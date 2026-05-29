from __future__ import annotations

from datetime import datetime
from typing import Any


def status_flow_summary(projected: list[Any]) -> dict[str, object]:
    status_counts: dict[str, int] = {}
    stage_counts = {
        "scheduler_selectable": 0,
        "waiting": 0,
        "suppressed": 0,
        "terminal": 0,
        "unknown": 0,
    }
    for item in projected:
        status = str(getattr(item, "status", None) or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
        if _is_executable_projection(item):
            stage_counts["scheduler_selectable"] += 1
        elif status == "blocked":
            stage_counts["waiting"] += 1
        elif status == "suppressed":
            stage_counts["suppressed"] += 1
        elif status in {"captured", "failed", "retired"}:
            stage_counts["terminal"] += 1
        else:
            stage_counts["unknown"] += 1
    return {
        "profile": "stormcrawler-inspired-url-status-v1",
        "source": "runtime_frontier_projection",
        "status_counts": dict(sorted(status_counts.items())),
        "stage_counts": stage_counts,
    }


def frontier_queue_summary(
    projected: list[Any],
    *,
    limit: int = 10,
) -> dict[str, object]:
    queues: dict[str, list[Any]] = {}
    for item in projected:
        queue_key = str(getattr(getattr(item, "apex_domain", None), "apex_hostname", "") or "unknown")
        queues.setdefault(queue_key, []).append(item)

    queue_rows: list[dict[str, object]] = []
    for queue_key, items in queues.items():
        priorities = [int(getattr(getattr(item, "hints", None), "priority_hint", 0) or 0) for item in items]
        queue_rows.append(
            {
                "queue_key": queue_key,
                "total": len(items),
                "eligible": sum(1 for item in items if _is_executable_projection(item)),
                "blocked": sum(1 for item in items if getattr(item, "status", None) == "blocked"),
                "suppressed": sum(1 for item in items if getattr(item, "status", None) == "suppressed"),
                "terminal": sum(1 for item in items if getattr(item, "status", None) in {"captured", "failed", "retired"}),
                "unknown": sum(
                    1
                    for item in items
                    if getattr(item, "status", None) not in {"queued", "retry", "revisit", "blocked", "suppressed", "captured", "failed", "retired"}
                ),
                "next_eligible_at": earliest_next_eligible_at(items),
                "max_priority": max(priorities) if priorities else None,
            }
        )
    queue_rows.sort(key=lambda row: (-int(row["total"]), str(row["queue_key"])))
    bounded_queue_rows = queue_rows[:limit]
    queue_truncated = len(queue_rows) > limit
    return {
        "profile": "heritrix-inspired-frontier-queue-summary-v1",
        "source": "runtime_frontier_projection",
        "queue_count": len(queue_rows),
        "limit": limit,
        "truncated": queue_truncated,
        "queue_limit": limit,
        "returned_queue_count": len(bounded_queue_rows),
        "queue_truncated": queue_truncated,
        "queues": bounded_queue_rows,
    }


def earliest_next_eligible_at(items: list[Any]) -> str | None:
    next_times = [
        next_eligible_at
        for item in items
        if isinstance((next_eligible_at := getattr(item, "next_eligible_at", None)), datetime)
    ]
    if not next_times:
        return None
    return min(next_times).isoformat()


def _is_executable_projection(item: Any) -> bool:
    status = str(getattr(item, "status", None) or "unknown")
    hints = getattr(item, "hints", None)
    return (
        status in {"queued", "retry", "revisit"}
        and bool(getattr(item, "eligible_by_domain", False))
        and getattr(item, "next_eligible_at", None) is None
        and getattr(hints, "suppression_hint", None) is None
    )
