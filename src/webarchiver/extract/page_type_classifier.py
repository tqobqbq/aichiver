from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

PageType = Literal["article", "listing", "product", "discussion", "profile", "other"]

PAGE_TYPE_CLASSIFIER_VERSION = "2026-05-18.1"


@dataclass(frozen=True, slots=True)
class PageTypeClassification:
    page_type: PageType
    confidence: float
    matched_signals: tuple[str, ...]
    classifier_version: str = PAGE_TYPE_CLASSIFIER_VERSION


_LISTING_URL_TOKENS = (
    "/list",
    "/index",
    "/page/",
    "/category/",
    "/tag/",
    "/search",
    "/forum",
    "/board",
    "/topics",
)

_DISCUSSION_URL_TOKENS = (
    "/thread/",
    "/topic/",
    "/post/",
    "/comments",
    "/discussion",
    "/reply",
)

_PROFILE_URL_TOKENS = (
    "/user/",
    "/users/",
    "/profile/",
    "/member/",
    "/author/",
    "/people/",
)

_PRODUCT_URL_TOKENS = (
    "/product/",
    "/products/",
    "/item/",
    "/sku/",
    "/p/",
    "/shop/",
    "/store/",
)

_ARTICLE_URL_TOKENS = (
    "/article/",
    "/articles/",
    "/blog/",
    "/post/",
    "/news/",
    "/story/",
    "/entry/",
)


def classify_page_type(
    *,
    url: str,
    title: str | None = None,
    content_blocks: int = 0,
    paragraph_count: int = 0,
    link_count: int = 0,
    structured_fields: dict | None = None,
) -> PageTypeClassification:
    url_lower = url.lower()
    matched: list[str] = []
    scores: dict[PageType, float] = {
        "article": 0.0,
        "listing": 0.0,
        "product": 0.0,
        "discussion": 0.0,
        "profile": 0.0,
        "other": 0.0,
    }

    for token in _LISTING_URL_TOKENS:
        if token in url_lower:
            scores["listing"] += 0.4
            matched.append(f"url_listing_token:{token}")
            break
    for token in _DISCUSSION_URL_TOKENS:
        if token in url_lower:
            scores["discussion"] += 0.4
            matched.append(f"url_discussion_token:{token}")
            break
    for token in _PROFILE_URL_TOKENS:
        if token in url_lower:
            scores["profile"] += 0.5
            matched.append(f"url_profile_token:{token}")
            break
    for token in _PRODUCT_URL_TOKENS:
        if token in url_lower:
            scores["product"] += 0.5
            matched.append(f"url_product_token:{token}")
            break
    for token in _ARTICLE_URL_TOKENS:
        if token in url_lower:
            scores["article"] += 0.4
            matched.append(f"url_article_token:{token}")
            break

    if re.search(r"/\d{4}/\d{2}/", url_lower):
        scores["article"] += 0.3
        matched.append("url_date_path")

    if paragraph_count >= 3 and content_blocks >= 2:
        scores["article"] += 0.3
        matched.append("paragraph_count>=3")

    if link_count > 30 and paragraph_count < 3:
        scores["listing"] += 0.4
        matched.append("link_count>30_low_paragraphs")

    if isinstance(structured_fields, dict):
        if any(key in structured_fields for key in ("price", "sku", "product_name", "in_stock")):
            scores["product"] += 0.4
            matched.append("structured_product_fields")
        if any(key in structured_fields for key in ("comments", "replies", "thread_id")):
            scores["discussion"] += 0.4
            matched.append("structured_discussion_fields")
        if any(key in structured_fields for key in ("author", "publish_date", "headline")):
            scores["article"] += 0.2
            matched.append("structured_article_fields")

    if title:
        title_lower = title.lower()
        if any(word in title_lower for word in ("forum", "board", "thread", "topic")):
            scores["discussion"] += 0.2
            matched.append("title_discussion_word")

    best_type = max(scores, key=lambda key: scores[key])
    best_score = scores[best_type]
    if best_score < 0.3:
        return PageTypeClassification(
            page_type="other",
            confidence=max(0.1, best_score),
            matched_signals=tuple(matched),
        )
    confidence = min(1.0, best_score)
    return PageTypeClassification(
        page_type=best_type,
        confidence=confidence,
        matched_signals=tuple(matched),
    )
