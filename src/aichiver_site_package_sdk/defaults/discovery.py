from __future__ import annotations

from urllib.parse import urljoin, urlsplit

from aichiver.capture.base import is_html_content_type
from aichiver.parsing.html import parse_html
from aichiver.url_identity import canonical_wire_url

from ..hooks import HookContractError
from ..state import UrlCandidate, UrlProcessState, UrlSubmissionResult

_URL_ATTRIBUTE_BY_TAG = {
    "a": "href",
    "area": "href",
    "audio": "src",
    "embed": "src",
    "iframe": "src",
    "img": "src",
    "link": "href",
    "script": "src",
    "source": "src",
    "track": "src",
    "video": "src",
}


def response_postprocess_hook(
    script: object,
    ctx: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script, ctx
    if state.response is None:
        raise HookContractError("response-postprocess requires a response")
    return state


def decode_or_parse_hook(
    script: object,
    ctx: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script, ctx
    response = state.response
    if response is None:
        raise HookContractError("decode-parse requires a response")
    if not is_html_content_type(response.content_type):
        state.decoded_text = None
        state.document = None
        return state
    charset = _charset(response.content_type) or "utf-8"
    try:
        decoded = response.body.decode(charset)
    except (LookupError, UnicodeDecodeError):
        decoded = response.body.decode("utf-8", errors="replace")
    state.decoded_text = decoded
    state.document = parse_html(decoded)
    return state


def discover_links_hook(
    script: object,
    ctx: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script
    response = state.response
    if response is None:
        raise HookContractError("discover-links requires a response")
    if state.document is None or state.decoded_text is None:
        return state
    base_url = _document_base(response.final_url, state.document)
    candidates = [UrlCandidate(url) for url in _document_urls(base_url, state.document)]
    urls = getattr(ctx, "urls", None)
    submit_many = getattr(urls, "submit_many", None)
    if not callable(submit_many):
        raise HookContractError("process context does not provide urls.submit_many")
    returned = submit_many(candidates)
    if not isinstance(returned, list) or len(returned) != len(candidates):
        raise HookContractError("urls.submit_many returned an invalid result batch")
    if any(type(item) is not UrlSubmissionResult for item in returned):
        raise HookContractError(
            "urls.submit_many must return UrlSubmissionResult items"
        )
    state.submission_results.extend(returned)
    return state


def learning_or_metrics_hook(
    script: object,
    ctx: object,
    state: UrlProcessState,
) -> UrlProcessState:
    del script, ctx
    return state


def _document_base(final_url: str, document: object) -> str:
    css_first = getattr(document, "css_first", None)
    if not callable(css_first):
        return final_url
    node = css_first("base[href]")
    attributes = getattr(node, "attributes", None)
    href = attributes.get("href") if isinstance(attributes, dict) else None
    if not isinstance(href, str) or not href.strip():
        return final_url
    candidate = urljoin(final_url, href)
    return candidate if _is_http_url(candidate) else final_url


def _document_urls(base_url: str, document: object) -> list[str]:
    root = getattr(document, "root", None)
    traverse = getattr(root, "traverse", None)
    if not callable(traverse):
        raise HookContractError("discover-links requires a parsed HTML document")
    urls: list[str] = []
    seen: set[str] = set()
    for node in traverse():
        attribute = _URL_ATTRIBUTE_BY_TAG.get(getattr(node, "tag", None))
        attributes = getattr(node, "attributes", None)
        if attribute is None or not isinstance(attributes, dict):
            continue
        value = attributes.get(attribute)
        if not isinstance(value, str) or not value.strip():
            continue
        candidate = urljoin(base_url, value.strip())
        if not _is_http_url(candidate):
            continue
        canonical = canonical_wire_url(candidate)
        if canonical in seen:
            continue
        seen.add(canonical)
        urls.append(canonical)
    return urls


def _is_http_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in {"http", "https"} and bool(parts.hostname)


def _charset(content_type: str | None) -> str | None:
    if content_type is None:
        return None
    for segment in content_type.split(";")[1:]:
        name, separator, value = segment.partition("=")
        if separator and name.strip().casefold() == "charset":
            return value.strip().strip('"') or None
    return None


__all__ = [
    "decode_or_parse_hook",
    "discover_links_hook",
    "learning_or_metrics_hook",
    "response_postprocess_hook",
]
