"""HTTP capture facade."""

from .facade import fetch_url, request_url
from .transport_pool import CaptureTransportPool

__all__ = ["CaptureTransportPool", "fetch_url", "request_url"]
