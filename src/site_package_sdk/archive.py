"""Capture fetched responses and read archived bytes through the current host call."""

from __future__ import annotations

from .rpc import expose

store = expose("archive.store")
read = expose("archive.read")
store_artifact = expose("archive.store_artifact")
read_artifact = expose("archive.read_artifact")


__all__ = ["store", "read", "store_artifact", "read_artifact"]
