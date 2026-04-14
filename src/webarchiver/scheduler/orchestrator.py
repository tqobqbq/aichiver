from __future__ import annotations

from webarchiver.capture.requests_capture import fetch_url
from webarchiver.parsing.comments import extract_comments
from webarchiver.parsing.links import extract_links
from webarchiver.parsing.metadata import extract_title
from webarchiver.parsing.page_classifier import classify_page
from webarchiver.parsing.text import extract_main_text


class CrawlOrchestrator:
    def crawl_once(self, url: str) -> dict[str, object]:
        capture = fetch_url(url)
        html = capture.html or ""
        title = extract_title(html)
        page_type = classify_page(capture.final_url or url, title=title)
        links = extract_links(capture.final_url or url, html)
        comments = extract_comments(html)
        text = extract_main_text(html)
        return {
            "capture": capture,
            "title": title,
            "page_type": page_type,
            "links": links,
            "comments": comments,
            "text": text,
        }
