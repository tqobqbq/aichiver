from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit


def with_run_policy_evidence(
    *,
    payload: dict[str, object],
    item: Any,
    strategy: Any,
) -> dict[str, object]:
    split = urlsplit(item.url.original_url)
    enriched = dict(payload)
    enriched["robots_policy_evidence"] = item.robots_policy_evidence or {
        "status": "not_evaluated",
        "target_url": item.url.original_url,
        "robots_url": f"{split.scheme}://{split.netloc}/robots.txt",
        "policy": dict(strategy.robots_policy),
        "missing": ["robots_body_not_available"],
    }
    enriched["rendering_policy_evidence"] = {
        "status": "selected_for_browser" if item.hints.should_render_hint else "not_selected_for_browser",
        "target_url": item.url.original_url,
        "should_render": item.hints.should_render_hint,
        "reason_tags": list(item.hints.reason_tags),
        "policy": dict(strategy.rendering_policy),
    }
    return enriched


def with_default_run_next_source(
    *,
    payload: dict[str, object],
    source: str,
) -> dict[str, object]:
    enriched = dict(payload)
    enriched["default_run_next_source"] = source
    limitations = enriched.get("limitations")
    if isinstance(limitations, list):
        enriched["limitations"] = [
            item
            for item in limitations
            if item != "not_default_run_next_path"
        ]
    return enriched
