"""Generic webpage processing after a package returns its acquired response."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from site_package_sdk import FetchRequest, ProcessUrlRequest, ProcessUrlResult
from site_package_sdk.state import create_url_process_state

from .discovery import decode_page, discover_links
from .page_value import observe_page_value

if TYPE_CHECKING:
    from aichiver.learning.topic.features import PageFeatureExtraction
    from aichiver.packages.context.base import DirectOperationContext


def process_page(
    context: DirectOperationContext, request: ProcessUrlRequest, result: ProcessUrlResult,
) -> tuple[ProcessUrlResult, PageFeatureExtraction | None]:
    if result.page is None or result.outcome != "completed":
        return result, None
    state = create_url_process_state(request)
    state.response = result.page
    state.fetch_request = FetchRequest(
        state.response.requested_url, method=state.response.request_method,
        body=state.response.request_body or b"", content_type=state.response.request_content_type,
    )
    state.capture_refs.extend(result.captures)
    decoded = decode_page(context, state)
    if isinstance(decoded, ProcessUrlResult):
        return replace(decoded, captures=result.captures), None
    observe_page_value(context, state)
    discover_links(context, state)
    return replace(result, page=None), state.page_extraction
