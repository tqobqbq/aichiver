from __future__ import annotations

from urllib.parse import urljoin, urlsplit
from contextlib import nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING, Callable

from selectolax.parser import HTMLParser

from aichiver.http_content_encoding import ContentDecodingError
from aichiver.db.enums import UrlKind
from aichiver.parsing.html import parse_html
from aichiver.parsing.text_encoding import decode_document
from aichiver.parsing.links import (
    ExtractedAsset,
    ExtractedLink,
    extract_document_references,
)
from aichiver.url_identity import UrlIdentity, url_identity
from aichiver.url_kinds import is_page_response

from site_package_sdk.results import ProcessUrlResult
from site_package_sdk.state import DiscoveredLinkReference, FetchRequest
from .page_value import PageObservation, observe_page_value

if TYPE_CHECKING:
    from aichiver.packages.context.base import DirectOperationContext


def process_page(
    context: DirectOperationContext, result: ProcessUrlResult, *, observe=nullcontext,
) -> tuple[ProcessUrlResult, PageObservation | None]:
    if result.outcome != "completed":
        return result, None
    response = result.page
    if not 200 <= response.status_code < 300:
        return replace(ProcessUrlResult.failed("http_error", reason_code=f"http_{response.status_code}"),
                       captures=result.captures), None
    if not is_page_response(response.url_kind, response.effective_mime_type or response.content_type):
        return replace(result, page=None), None
    with observe("decode"):
        try:
            body = response.decoded_body()
        except ContentDecodingError as exc:
            request = FetchRequest(
                response.requested_url, method=response.request_method,
                body=response.request_body or b"", content_type=response.request_content_type,
            )
            error_message = str(exc)
            context.stages.call("archive.stage_failure", lambda: context.archive.stage_failure(
                request, error_kind="content_decoding_error", error_message=error_message, response=response,
            ))
            return replace(ProcessUrlResult.failed("content_decoding_error"), captures=result.captures), None
        decoded = decode_document(body, response.content_type).text
        document = parse_html(decoded)
    with observe("page_lineage"):
        snapshot = context.learning.status_lineage()
    learns = snapshot.frontier is not None
    page = observe_page_value(
        context, response, decoded, snapshot.keyword_matcher, tree=document, observe=observe,
    ) if learns else None
    base_url = _document_base(response.final_url, document)
    with observe("link_extraction"):
        extracted = extract_document_references(base_url, document, evidence="text" if learns else False)
    with observe("link_references"):
        references = _discovered_references(
            extracted.ordered,
            source_percentile=None if page is None else page.prediction.percentile,
            check_cancelled=context.cancellation.raise_if_cancelled,
        )
    with observe("link_submission"):
        context.stages.call("urls.submit_discovered", lambda: context.urls.submit_identified_links(references))
    return replace(result, page=None), page


def _discovered_references(
    references: tuple[ExtractedLink | ExtractedAsset, ...],
    *,
    source_percentile: float | None,
    check_cancelled: Callable[[], None] | None = None,
) -> list[tuple[DiscoveredLinkReference, UrlIdentity]]:
    result = []
    for reference in references:
        if check_cancelled is not None:
            check_cancelled()
        try:
            identity = url_identity(reference.target_url)
        except (TypeError, ValueError):
            continue
        asset = isinstance(reference, ExtractedAsset)
        dependency = asset and reference.presentation_dependency
        kind = (UrlKind.ATTACHMENT if reference.kind == "attachment" else UrlKind.RESOURCE) if asset else UrlKind.PAGE
        link = DiscoveredLinkReference(
            identity.canonical_url, kind=kind, source_percentile=source_percentile,
            anchor_text=(reference.semantic_text if asset else reference.anchor_text) or "",
            presentation_dependency=dependency,
        )
        result.append((link, identity))
    return result


def _document_base(final_url: str, document: HTMLParser) -> str:
    node = document.css_first("base[href]")
    href = None if node is None else node.attributes.get("href")
    if href is None or not href.strip():
        return final_url
    candidate = urljoin(final_url, href)
    return candidate if _is_http_url(candidate) else final_url


def _is_http_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in {"http", "https"} and bool(parts.hostname)


__all__ = ["process_page"]
