from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse


@dataclass(slots=True)
class LinkFeatures:
    same_domain: bool
    likely_content_path: bool
    looks_like_trap: bool
    anchor_text: str | None
    surrounding_text: str | None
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
    looks_like_trap = any(token in path for token in ["/calendar", "/search", "/print"]) or len(target.query) > 200
    return LinkFeatures(
        same_domain=same_domain,
        likely_content_path=likely_content_path,
        looks_like_trap=looks_like_trap,
        anchor_text=anchor_text,
        surrounding_text=surrounding_text,
        dom_region=dom_region,
        source_page_score=source_page_score,
    )
