from __future__ import annotations

from typing import Any


def with_run_policy_evidence(
    *,
    payload: dict[str, object],
    item: Any,
    strategy: Any,
) -> dict[str, object]:
    enriched = dict(payload)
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
