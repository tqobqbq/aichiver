from site_package_sdk import DefaultSiteScript, ProcessUrlRequest, ProcessUrlResult


class NoFetchSite(DefaultSiteScript):
    def can_admit_url(self, url: str) -> bool:
        del url
        return False

    def process_url(self, ctx, request: ProcessUrlRequest) -> ProcessUrlResult:
        ctx.urls.suppress(request.url_id, reason="package-blacklist")
        return ProcessUrlResult.skipped("package-blacklist")


NO_FETCH_SITE = NoFetchSite()

__all__ = ["NO_FETCH_SITE", "NoFetchSite"]
