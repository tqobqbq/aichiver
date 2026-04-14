from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

SCRIPT_ROOT = Path(__file__).resolve().parent

DOMAIN_SCRIPT_MAP = {
    "example.com": "domain/example_com.py",
}

DEFAULT_SCRIPT_MAP = {
    "requests": "domain/requests_baseline.py",
    "playwright": "domain/playwright_baseline.py",
}


def route_url(url: str) -> str | None:
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return None
    parts = host.split(".")
    apex = ".".join(parts[-2:]) if len(parts) >= 2 else host
    relative = DOMAIN_SCRIPT_MAP.get(apex)
    if relative:
        return str((SCRIPT_ROOT / relative).resolve())
    return str((SCRIPT_ROOT / DEFAULT_SCRIPT_MAP["requests"]).resolve())
