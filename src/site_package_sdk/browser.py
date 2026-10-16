"""Fetch rendered pages using a browser context owned by the current call."""

from .rpc import expose

fetch = expose("browser.fetch")

__all__ = ["fetch"]
