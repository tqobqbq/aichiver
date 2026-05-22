from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import parse_qs, unquote, urlparse


_QUERY_TRAP_TOTAL_VALUE_THRESHOLD = 8
_QUERY_TRAP_REPEATED_VALUE_THRESHOLD = 4


@dataclass(slots=True)
class LinkFeatures:
    same_domain: bool
    likely_content_path: bool
    looks_like_trap: bool
    anchor_text: str | None
    surrounding_text: str | None
    target_url_text: str
    dom_region: str | None
    source_page_score: int


def compute_features(
    source_url: str,
    target_url: str,
    anchor_text: str | None = None,
    surrounding_text: str | None = None,
    dom_region: str | None = None,
    source_page_score: int = 0,
) -> LinkFeatures:
    source = urlparse(source_url)
    target = urlparse(target_url)
    same_domain = source.netloc.lower() == target.netloc.lower()
    path = target.path.lower()
    likely_content_path = any(token in path for token in ["/post/", "/article/", "/thread/", "/topic/", "/author/", "/tag/"])
    looks_like_trap = (
        any(token in path for token in ["/calendar", "/search", "/print"])
        or len(target.query) > 200
        or _looks_like_query_trap(target.query)
    )
    return LinkFeatures(
        same_domain=same_domain,
        likely_content_path=likely_content_path,
        looks_like_trap=looks_like_trap,
        anchor_text=anchor_text,
        surrounding_text=surrounding_text,
        target_url_text=_target_url_text(target),
        dom_region=dom_region,
        source_page_score=source_page_score,
    )


def _target_url_text(target) -> str:
    decoded = unquote(" ".join(part for part in (target.path, target.query) if part))
    return re.sub(r"[\W_]+", " ", decoded, flags=re.UNICODE).strip()


def _looks_like_query_trap(raw_query: str) -> bool:
    query = parse_qs(raw_query, keep_blank_values=True)
    if not query:
        return False
    total_values = sum(len(values) for values in query.values())
    if total_values >= _QUERY_TRAP_TOTAL_VALUE_THRESHOLD:
        return True
    return any(len(values) >= _QUERY_TRAP_REPEATED_VALUE_THRESHOLD for values in query.values())
