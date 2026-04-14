from __future__ import annotations

import re
from urllib.parse import urlparse

from webarchiver.db.enums import PageType

ARTICLE_PATTERNS = [r"/\d{4}/\d{2}/", r"/post/", r"/article/"]
THREAD_PATTERNS = [r"/thread/", r"/topic/", r"/discussion/"]
TAG_PATTERNS = [r"/tag/", r"/tags/"]
AUTHOR_PATTERNS = [r"/author/", r"/user/"]
ARCHIVE_PATTERNS = [r"/archive/", r"/archives/", r"/\d{4}/"]
SEARCH_PATTERNS = [r"[?&]q=", r"/search"]
LISTING_PATTERNS = [r"/page/\d+", r"/category/", r"/forum/"]


def classify_page(url: str, title: str | None = None) -> PageType:
    parsed = urlparse(url)
    target = f"{parsed.path}?{parsed.query}" if parsed.query else parsed.path
    if target in {"", "/"}:
        return PageType.HOME
    for pattern in SEARCH_PATTERNS:
        if re.search(pattern, target, flags=re.IGNORECASE):
            return PageType.SEARCH
    for pattern in THREAD_PATTERNS:
        if re.search(pattern, target, flags=re.IGNORECASE):
            return PageType.THREAD
    for pattern in ARTICLE_PATTERNS:
        if re.search(pattern, target, flags=re.IGNORECASE):
            return PageType.ARTICLE
    for pattern in TAG_PATTERNS:
        if re.search(pattern, target, flags=re.IGNORECASE):
            return PageType.TAG
    for pattern in AUTHOR_PATTERNS:
        if re.search(pattern, target, flags=re.IGNORECASE):
            return PageType.AUTHOR
    for pattern in ARCHIVE_PATTERNS:
        if re.search(pattern, target, flags=re.IGNORECASE):
            return PageType.ARCHIVE
    for pattern in LISTING_PATTERNS:
        if re.search(pattern, target, flags=re.IGNORECASE):
            return PageType.LISTING
    return PageType.OTHER
