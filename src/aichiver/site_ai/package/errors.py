from __future__ import annotations


class SitePackageError(RuntimeError):
    """A package layout or durability operation failed."""


__all__ = ["SitePackageError"]
