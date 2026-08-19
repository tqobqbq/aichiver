from __future__ import annotations


class PackageRepositoryError(RuntimeError):
    """The durable package object store could not prove an operation."""


class PackageRefConflict(PackageRepositoryError):
    """A Git ref no longer contains the expected object."""


class PackageRepositoryTimeout(PackageRepositoryError):
    """A bounded Git command exceeded its repository deadline."""


__all__ = [
    "PackageRefConflict",
    "PackageRepositoryError",
    "PackageRepositoryTimeout",
]
