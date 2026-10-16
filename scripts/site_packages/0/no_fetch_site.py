from site_package_sdk import (
    CaptureRef,
    DefaultSiteScript,
    ProcessUrlRequest,
    ProcessUrlResult,
    RenderResult,
    urls,
)


class PackageZeroNoFetchSite(DefaultSiteScript):
    def can_admit_url(self, url: str) -> bool:
        del url
        return False

    def process_url(self, request: ProcessUrlRequest) -> ProcessUrlResult:
        urls.suppress(request.url_id, reason="runtime-blacklist")
        return ProcessUrlResult.skipped("runtime-blacklist")

    def capture_url(self, url: str, **kwargs: object) -> None:
        del url, kwargs
        return None

    def render(self, url: str, capture: CaptureRef) -> RenderResult:
        del url, capture
        return RenderResult.empty(status_code=404)


NO_FETCH_SITE = PackageZeroNoFetchSite()

__all__ = ["NO_FETCH_SITE", "PackageZeroNoFetchSite"]
