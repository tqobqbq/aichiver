from __future__ import annotations

from ..defaults import (
    archive_response_hook,
    build_request_hook,
    decode_or_parse_hook,
    discover_links_hook,
    fetch_url_hook,
    learning_or_metrics_hook,
    response_postprocess_hook,
)
from ..hooks import HookChain, run_process_hooks


def default_process_hooks() -> HookChain:
    return HookChain(
        [
            ("build-request", build_request_hook),
            ("fetch-url", fetch_url_hook),
            ("response-postprocess", response_postprocess_hook),
            ("decode-parse", decode_or_parse_hook),
            ("discover-links", discover_links_hook),
            ("archive-response", archive_response_hook),
            ("learning-metrics", learning_or_metrics_hook),
        ]
    )


__all__ = ["default_process_hooks", "run_process_hooks"]
