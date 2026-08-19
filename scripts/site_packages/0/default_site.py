from site_package_sdk import DefaultSiteScript


class PackageZeroDefaultSite(DefaultSiteScript):
    pass


DEFAULT_SITE = PackageZeroDefaultSite()

__all__ = ["DEFAULT_SITE", "PackageZeroDefaultSite"]
