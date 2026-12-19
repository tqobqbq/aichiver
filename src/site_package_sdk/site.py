"""Package entrypoints, resident execution and SDK invocation.

router.select(url, function_name, kwargs) dispatches can_admit_url(url) -> exact bool,
process_url(request) -> ProcessUrlResult and render(url, capture) -> RenderResult.
It may return a result or coroutine. DefaultSiteScript is an optional implementation;
its process_url fetches and archives for host-side analysis, and its render reads a
saved Capture. Custom render(url, capture) must honor the selected capture rather than
silently serving the latest business version when an older or failed capture is
requested; represent failed captures as failure state or delegate to
DefaultSiteScript.render. Use package-relative imports and module-level site instances.

One resident Cell serves each package. Up to router.PROCESS_URL_CONCURRENCY (a positive
integer, default 1) process_url calls run together. Render, admission and frontend.read
may run beside any call and must only read; periodic tasks and frontend actions exclude
other writers. Module globals are discardable caches, never per-call data, self-created
clients or changed process settings. Cancellation may restart the Cell and interrupt
its other calls. Published source and its resources/ release assets are immutable;
see --api current for writable call and package directories.

SDK modules act on the current call; no ctx is passed. Synchronous code imports them
from site_package_sdk; coroutines import from site_package_sdk.aio and await the same
functions. current remains synchronous. Await all child tasks before returning;
transaction ownership is documented by --api db. Return only builtin or SDK values.

process_url handles automatic and explicit requests, including GET and POST inputs.
ProcessUrlResult.completed(*captures) means processing succeeded; it does not claim
that the selected URL was fetched, and business-table work may complete without a
Capture. Other results are skipped, failed(error_kind), or deferred(reason_code,
retry_after_seconds=...). Propagate child deferrals instead of returning completed.
The default fetch hook preserves whole-page verification as permission_denied,
even on HTTP 200. Only a 2xx response can count as HTTP success. Other statuses return failed(http_error)
and retain their captures; transport failures are failures even if handled by a script.
Only an observed 2xx request contributes to the apex success counter.
Selected-GET observations and link submission are explicit capabilities (--api urls);
acquisition failure receipts are documented by --api archive.
"""

from __future__ import annotations

from .hooks import HookChain, run_process_hooks
from .results import CaptureRef, ProcessUrlResult, RenderResult
from .state import ProcessUrlRequest, create_url_process_state


class DefaultSiteScript:
    def __init__(self) -> None:
        from .pipelines.process_url import default_process_hooks

        self.process_hooks: HookChain = default_process_hooks()

    def can_admit_url(self, url: str) -> bool:
        return True

    async def process_url(self, request: ProcessUrlRequest) -> ProcessUrlResult:
        """Fetch and archive; the host consumes the returned response."""
        return await run_process_hooks(self, create_url_process_state(request), self.process_hooks)

    def render(self, url: str, capture: CaptureRef) -> RenderResult:
        """Serve saved bytes, using text/html for pages with an unknown declaration."""
        from aichiver.http_content_encoding import ContentDecodingError
        from aichiver.db.enums import UrlKind
        from aichiver.url_kinds import kind_from_mime
        from . import archive

        saved = archive.read(url=url, capture=capture)
        if saved.error_kind is not None or saved.body is None:
            return RenderResult.json({
                "error": saved.error_kind or "acquisition_failed", "message": saved.error_message,
            }, status_code=502)
        try:
            body = saved.decoded_body()
        except ContentDecodingError as error:
            return RenderResult.json({
                "error": "content_decoding_error", "message": str(error),
            }, status_code=502)
        media_type = saved.content_type
        if saved.url_kind == UrlKind.PAGE and kind_from_mime(media_type) != UrlKind.PAGE:
            media_type = "text/html"
        return RenderResult(body=body, media_type=media_type, status_code=200)


__all__ = [
    "DefaultSiteScript",
]
