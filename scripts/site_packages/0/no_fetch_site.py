from site_package_sdk import (
    CaptureRef,
    DefaultSiteScript,
    ProcessUrlRequest,
    ProcessUrlResult,
    RenderResult,
)


class PackageZeroNoFetchSite(DefaultSiteScript):
    def can_admit_url(self, url: str) -> bool:
        del url
        return False

    def process_url(self, ctx, request: ProcessUrlRequest) -> ProcessUrlResult:
        ctx.urls.suppress(request.url_id, reason="runtime-blacklist")
        return ProcessUrlResult.skipped("runtime-blacklist")

    def render(self, ctx, url: str, capture: CaptureRef) -> RenderResult:
        del ctx, url, capture
        return RenderResult.empty(status_code=404)


NO_FETCH_SITE = PackageZeroNoFetchSite()

__all__ = ["NO_FETCH_SITE", "PackageZeroNoFetchSite"]
