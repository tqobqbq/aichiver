from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

SCRIPT_ROOT = Path(__file__).resolve().parent


def route_url(url: str) -> str | None:
    path = urlparse(url).path or "/"
    if path.startswith("/article/") or path.startswith("/post/"):
        return str(SCRIPT_ROOT / "capture_detail.py")
    if path == "/" or path.startswith("/page/") or path.startswith("/archive/"):
        return str(SCRIPT_ROOT / "capture_listing.py")
    return None
