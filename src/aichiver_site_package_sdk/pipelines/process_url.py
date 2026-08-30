from __future__ import annotations

from ..defaults.archive import archive_response_hook
from ..defaults.discovery import (
    decode_or_parse_hook,
    discover_links_hook,
    response_postprocess_hook,
)
from ..defaults.fetch import build_request_hook, fetch_url_hook
from ..defaults.page_value import observe_page_value_hook
from ..hooks import HookChain


def default_process_hooks() -> HookChain:
    return HookChain(
        [
            ("build-request", build_request_hook),
            ("fetch-url", fetch_url_hook),
            ("response-postprocess", response_postprocess_hook),
            ("decode-parse", decode_or_parse_hook),
            ("page-value", observe_page_value_hook),
            ("discover-links", discover_links_hook),
            ("archive-response", archive_response_hook),
        ]
    )


__all__ = ["default_process_hooks"]
