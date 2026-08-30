from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urljoin, urlsplit

from aichiver.capture.base import is_html_content_type
from aichiver.learning.discovery.asset_scoring import score_asset
from aichiver.learning.discovery.link_features import extract_html_link_features
from aichiver.parsing.html import parse_html
from aichiver.parsing.links import (
    ExtractedAsset,
    ExtractedLink,
    extract_document_references,
)
from aichiver.url_identity import canonical_wire_url

from ..hooks import HookContractError
from ..learning import KeywordMatcherSnapshot
from .learning_status import (
    operation_keyword_matcher,
    operation_learning_snapshot,
    operation_predicts,
)
from .page_value import source_page_score as _source_page_score
from ..state import (
    DiscoverySubmissionResult,
    FeatureVector,
    HtmlLinkReference,
    UrlCandidate,
    UrlProcessState,
    UrlSubmissionResult,
)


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
    try:
        state.document = parse_html(decoded)
    except Exception:
        state.document = None
    return state


def submit_discovered_html(
    ctx: object,
    links: Iterable[HtmlLinkReference],
    *,
    source_page_score: int | None = None,
) -> DiscoverySubmissionResult:
    """Thin SDK wrapper around the host-backed complete discovery helper."""

    batch = tuple(links)
    urls = getattr(ctx, "urls", None)
    submit = getattr(urls, "submit_discovered_html", None)
    if not callable(submit):
        raise HookContractError(
            "process context does not provide urls.submit_discovered_html"
        )
    returned = submit(
        batch,
        source_page_score=source_page_score,
    )
    if type(returned) is not DiscoverySubmissionResult:
        raise HookContractError(
            "urls.submit_discovered_html returned an invalid result"
        )
    if len(returned.submissions) != len(batch):
        raise HookContractError(
            "urls.submit_discovered_html returned an invalid result batch"
        )
    return returned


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

    source_page_score = _source_page_score(state)
    base_url = _document_base(response.final_url, state.document)
    extracted = extract_document_references(
        base_url,
        state.decoded_text,
        document=state.document,
    )
    snapshot = operation_learning_snapshot(getattr(ctx, "learning", None))
    matcher = operation_keyword_matcher(snapshot)
    html = _html_references(
        extracted.html_links,
        source_page_score=source_page_score,
        matcher=matcher,
        extract_features=operation_predicts(snapshot),
    )
    discovery = submit_discovered_html(
        ctx,
        html,
        source_page_score=source_page_score,
    )
    state.submission_results.extend(discovery.submissions)

    assets = _asset_candidates(
        extracted.assets,
        source_page_score=source_page_score,
        matcher=matcher,
    )
    if assets:
        urls = getattr(ctx, "urls", None)
        submit_many = getattr(urls, "submit_many", None)
        if not callable(submit_many):
            raise HookContractError("process context does not provide urls.submit_many")
        returned = submit_many(assets)
        _validate_submission_batch(returned, len(assets), method="urls.submit_many")
        state.submission_results.extend(returned)
    return state


def _html_references(
    links: tuple[ExtractedLink, ...],
    *,
    source_page_score: int | None,
    matcher: KeywordMatcherSnapshot | None,
    extract_features: bool,
) -> tuple[HtmlLinkReference, ...]:
    result: list[HtmlLinkReference] = []
    seen: set[str] = set()
    for link in links:
        canonical = _canonical_or_none(link.target_url)
        if canonical is None or canonical in seen:
            continue
        seen.add(canonical)
        features = FeatureVector(())
        if extract_features:
            extracted = extract_html_link_features(
                link,
                source_direct_score=source_page_score,
                matcher=matcher,
            )
            features = FeatureVector(extracted.indices)
        result.append(
            HtmlLinkReference(canonical, features)
        )
    return tuple(result)


def _asset_candidates(
    assets: tuple[ExtractedAsset, ...],
    *,
    source_page_score: int | None,
    matcher: KeywordMatcherSnapshot | None,
) -> list[UrlCandidate]:
    result: list[UrlCandidate] = []
    seen: set[str] = set()
    source_score = 0 if source_page_score is None else source_page_score
    for asset in assets:
        canonical = _canonical_or_none(asset.target_url)
        if canonical is None or canonical in seen:
            continue
        seen.add(canonical)
        scored = score_asset(
            asset,
            source_direct_score=source_score,
            matcher=matcher,
        )
        result.append(
            UrlCandidate(
                canonical,
                score=scored.score,
                topic_score=scored.score,
                one_hop_score=None,
                uncertainty=0,
            )
        )
    return result


def _validate_submission_batch(
    returned: object,
    expected: int,
    *,
    method: str,
) -> None:
    if not isinstance(returned, list) or len(returned) != expected:
        raise HookContractError(f"{method} returned an invalid result batch")
    if any(type(item) is not UrlSubmissionResult for item in returned):
        raise HookContractError(f"{method} must return UrlSubmissionResult items")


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


def _canonical_or_none(value: str) -> str | None:
    try:
        return canonical_wire_url(value)
    except (TypeError, ValueError):
        return None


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
    "response_postprocess_hook",
    "submit_discovered_html",
]
