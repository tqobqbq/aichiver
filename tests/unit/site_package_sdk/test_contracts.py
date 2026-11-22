from __future__ import annotations

from tests.helpers.sdk_host import analysis_context, run

from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from site_package_sdk import (
    ArchiveReadResult,
    ArchiveStoreResult,
    CaptureRef,
    DefaultSiteScript,
    DiscoverySubmissionResult,
    FetchError,
    FetchRequest,
    FetchedResponse,
    HookChain,
    HookContractError,
    DiscoveredLinkReference,
    KeywordMatcherSnapshot,
    LearningLineageSnapshot,
    LearningPrediction,
    PeriodicResult,
    ProcessUrlRequest,
    ProcessUrlResult,
    RenderResult,
    RateLimitDeferred,
    UrlCandidate,
    UrlSubmissionResult,
    UrlProcessState,
)
from site_package_sdk.defaults.archive import archive_response_hook
from aichiver.crawl.analysis import process_page
from aichiver.crawl.analysis.discovery import _discovered_references
from site_package_sdk.defaults.fetch import fetch_url_hook
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.learning.topic.features import extract_vocabulary_page_features
from aichiver.parsing.html import parse_html
from aichiver.parsing.links import extract_document_references
from aichiver.packages.contracts import PackageCallCancelled, PackageCallTimedOut, PackageContractError
from tests.helpers.sdk_host import capabilities, sdk_call


def test_periodic_result_and_rate_limit_exception_are_public_sdk_contracts() -> None:
    from aichiver.capture.politeness.contracts import RateLimitDeferred as HostDeferred

    assert RateLimitDeferred is HostDeferred
    assert PeriodicResult.completed().retry_after_seconds is None
    result = PeriodicResult.deferred("rate_limited", retry_after_seconds=17)
    assert result.outcome == "deferred"
    assert result.reason_code == "rate_limited"
    assert result.retry_after_seconds == 17
    with pytest.raises(ValueError, match="completed"):
        PeriodicResult("completed", "rate_limited", 17)
    with pytest.raises(ValueError, match="skipped"):
        PeriodicResult("skipped")


@pytest.mark.parametrize("delay", [False, 0, -1, 0.5, 2**31])
def test_periodic_retry_delay_must_fit_a_positive_schedule_integer(delay) -> None:
    with pytest.raises((ValueError, TypeError), match="retry_after_seconds"):
        PeriodicResult.deferred("rate_limited", retry_after_seconds=delay)


@pytest.mark.parametrize("method", ("GET", "POST"))
@pytest.mark.parametrize("proxy", [{"proxy_url": "http://localhost:8080"}, {"proxy_route": "sample"}])
def test_process_modes_share_archive_policy_and_forward_request_options(method, proxy):
    calls = []
    response = replace(_response(), request_method=method)
    stored = ArchiveStoreResult(CaptureRef(method.lower(), 12), created=True)

    def fetch(url, **kwargs):
        calls.append((url, kwargs))
        return response

    def store(value, *, if_changed=False):
        assert value is response
        assert if_changed is True
        return stored

    script = DefaultSiteScript()
    body = b"query=example" if method == "POST" else b""
    with sdk_call({f"http.{method.lower()}": fetch, "archive.store": store,
                   "urls.stage_fetch_observation": lambda response: None,
                   "learning.status_lineage": lambda: LearningLineageSnapshot()}):
        result = run(script.process_url(
            replace(_request(), method=method, body=body, **proxy),
        ))

    assert result == ProcessUrlResult.completed(CaptureRef(method.lower(), 12), page=response)
    assert calls[0][0] == "https://example.com/path"
    if method == "POST":
        assert calls[0][1]["body"] == body
    assert calls[0][1].items() >= proxy.items()


@pytest.mark.parametrize(
    "kwargs", [{"method": "DELETE"}, {"body": b"payload"}, {"content_type": "text/plain"}],
)
def test_default_manual_capture_rejects_invalid_request_before_fetch(kwargs):
    with sdk_call({}), pytest.raises(ValueError, match="GET without a body or a POST"):
        run(DefaultSiteScript().process_url(replace(_request(), **kwargs)))


def test_archive_store_preserves_normalized_content_and_acquisition_timing():
    from site_package_sdk import archive

    finished_at = datetime(2026, 10, 16, tzinfo=UTC)
    response = replace(_response(), finished_at=finished_at, elapsed_ns=123_456_789)
    stored = ArchiveStoreResult(CaptureRef("get", 12), created=False)
    calls = []

    def store(value, *, if_changed):
        calls.append("store")
        assert value.body == b"transformed"
        assert value.finished_at == finished_at
        assert value.elapsed_ns == 123_456_789
        assert if_changed is True
        return stored

    with sdk_call({"archive.store": store}):
        assert archive.store(response.with_content(body=b"transformed"), if_changed=True) is stored
    assert calls == ["store"]


def test_synthetic_response_uses_construction_time_and_zero_duration():
    before = datetime.now(UTC)
    response = _response()
    assert before <= response.finished_at <= datetime.now(UTC)
    assert response.elapsed_ns == 0


def _request() -> ProcessUrlRequest:
    return ProcessUrlRequest(
        url="https://example.com/path",
        url_id=7,
        apex_domain_id=3,
        apex_hostname="example.com",
    )


FRONTIER = load_topic_learning_policy().frontier


class _Learning:
    """The host-side learning capability seen by default page analysis."""

    def __init__(self, *, frontier=FRONTIER, matcher=None, prediction=None):
        self.lineage = LearningLineageSnapshot(frontier, matcher)
        self.prediction = prediction or LearningPrediction.unavailable()
        self.lineage_calls = 0
        self.observed = []

    def status_lineage(self) -> LearningLineageSnapshot:
        self.lineage_calls += 1
        return self.lineage

    def observe_page(self, extraction) -> LearningPrediction:
        self.observed.append(extraction)
        return self.prediction


def _response(*, body: bytes = b"body", content_type: str | None = "text/plain"):
    return FetchedResponse(
        requested_url="https://example.com/path",
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=body,
        status_code=200,
        content_type=content_type,
        final_url="https://example.com/final",
    )


def test_process_result_enforces_its_retry_contract() -> None:
    assert ProcessUrlResult.completed().outcome == "completed"
    assert ProcessUrlResult.skipped("not-target").outcome == "skipped"
    assert ProcessUrlResult.deferred("rate-limit", retry_after_seconds=30).retry_after_seconds == 30
    for invalid in (
        lambda: ProcessUrlResult("skipped", reason_code="valid", retry_after_seconds=1),
        lambda: ProcessUrlResult.deferred("wait", retry_after_seconds=True),
        lambda: ProcessUrlResult.deferred("wait", retry_after_seconds=86_401),
        lambda: ProcessUrlResult("deferred", reason_code="wait"),
        lambda: ProcessUrlResult("bogus"),
    ):
        with pytest.raises(ValueError, match="retry_after_seconds"):
            invalid()


def test_handled_failure_requires_an_error_kind_and_stops_hooks() -> None:
    result = ProcessUrlResult.failed("network_error", reason_code="source-unavailable")
    with pytest.raises(ValueError):
        ProcessUrlResult("failed")
    with pytest.raises(ValueError):
        ProcessUrlResult.failed("misspelled-error")
    with pytest.raises(ValueError):
        ProcessUrlResult("completed", error_kind="network_error")
    with pytest.raises(ValueError):
        ProcessUrlResult("failed", error_kind="network_error", retry_after_seconds=10)

    def should_not_run(script, state):
        raise AssertionError("failed hook must stop discovery and success processing")

    script = DefaultSiteScript()
    script.process_hooks = HookChain([
        ("handled-failure", lambda script, state: result),
        ("after-failure", should_not_run),
    ])
    assert run(script.process_url(_request())) == result


def test_learning_protocol_and_new_types_are_exported_by_public_facade() -> None:
    import site_package_sdk as implementation
    import site_package_sdk as public

    exported = (
        "DiscoverySubmissionResult",
        "DiscoveredLinkReference",
        "KeywordMatcherSnapshot",
        "LearningLineageSnapshot",
        "LearningPrediction",
    )
    for name in exported:
        assert name in implementation.__all__
        assert name in public.__all__
        assert getattr(public, name) is getattr(implementation, name)
    learning = getattr(public, "learning")
    assert not any(
        hasattr(learning, name)
        for name in ("record", "reset", "save", "update")
    )


def test_capture_ref_public_codec_is_lossless_and_namespace_explicit() -> None:
    value = CaptureRef("post", 9_007_199_254_740_993)
    encoded = value.to_public_json()
    assert encoded == {"kind": "post", "id": "9007199254740993"}
    assert CaptureRef.from_public_json(encoded) == value
    assert CaptureRef.from_public_json({"kind": "get", "id": "9223372036854775807"}) == CaptureRef(
        "get", 9_223_372_036_854_775_807,
    )
    for invalid in (1, "01", "+1", " 1", "1.0", "1e1", "9223372036854775808"):
        with pytest.raises((TypeError, ValueError)):
            CaptureRef.from_public_json({"kind": "get", "id": invalid})


def test_fetched_response_with_content_preserves_content_type_for_none() -> None:
    original = _response(content_type="Text/HTML; Charset=utf-8")
    preserved = original.with_content(body=b"fixed")
    replaced = original.with_content(
        body=b"binary",
        content_type="application/octet-stream",
    )
    assert preserved.body == b"fixed"
    assert preserved.content_type == 'text/html; charset="utf-8"'
    assert replaced.content_type == "application/octet-stream"


def test_derived_content_updates_mime_without_reviving_nonpage_or_skipped_response():
    page = replace(_response(content_type="text/html"), url_kind="page", effective_mime_type="text/html")
    binary = page.with_content(body=b"binary", content_type="application/octet-stream")
    assert binary.url_kind == "attachment" and binary.effective_mime_type == "application/octet-stream"
    skipped = replace(binary, skip_reason="response_not_admitted")
    rendered = skipped.with_content(body=b"<p>partial preview</p>", content_type="text/html")
    assert rendered.url_kind == "attachment" and rendered.skip_reason == "response_not_admitted"


def test_caller_content_type_contracts_remain_strict():
    with pytest.raises(ValueError, match="type/subtype"):
        FetchRequest("https://example.com/", method="POST", content_type="image")
    with pytest.raises(ValueError, match="type/subtype"):
        _response(content_type="image")
    with pytest.raises(ValueError, match="type/subtype"):
        _response().with_content(body=b"replacement", content_type="image")
    with pytest.raises(ValueError, match="type/subtype"):
        replace(_response(), request_content_type="image")


@pytest.mark.parametrize(
    ("fetch_request", "expected_observations"),
    (
        (FetchRequest("https://example.com/path"), 1),
        (FetchRequest("https://other.example/resource"), 0),
        (
            FetchRequest(
                "https://example.com/path",
                method="POST",
                body=b"query",
                content_type="application/octet-stream",
            ),
            0,
        ),
    ),
)
def test_default_fetch_stages_only_the_selected_frontier_get(
    fetch_request: FetchRequest,
    expected_observations: int,
) -> None:
    class Http:
        @staticmethod
        def get(url: str, **_kwargs: object) -> FetchedResponse:
            return FetchedResponse(
                requested_url=url,
                request_method="GET",
                request_body=None,
                request_content_type=None,
                body=b"get",
                status_code=200,
                content_type="text/plain",
                final_url=url,
            )

        @staticmethod
        def post(url: str, **kwargs: object) -> FetchedResponse:
            return FetchedResponse(
                requested_url=url,
                request_method="POST",
                request_body=kwargs["body"],
                request_content_type=kwargs.get("content_type"),
                body=b"post",
                status_code=200,
                content_type="text/plain",
                final_url=url,
            )

    observations: list[FetchedResponse] = []
    host = {**capabilities(http=Http()), "urls.stage_fetch_observation": observations.append}
    state = UrlProcessState(_request(), fetch_request=fetch_request)

    with sdk_call(host):
        returned = run(fetch_url_hook(object(), state))

    assert returned is state
    assert state.response is not None
    assert len(observations) == expected_observations


@pytest.mark.parametrize(
    ("fetch_request", "selected_get"),
    (
        (FetchRequest("https://example.com/path"), True),
        (FetchRequest("https://other.example/resource"), False),
        (
            FetchRequest(
                "https://example.com/path",
                method="POST",
                body=b"query",
                content_type="application/octet-stream",
            ),
            False,
        ),
    ),
)
@pytest.mark.parametrize("failure_type, wrapped, kind", [
    (TimeoutError, False, "timeout"),
    (httpx.ReadTimeout, True, "timeout"),
    (httpx.LocalProtocolError, False, "runtime_error"),
    (httpx.LocalProtocolError, True, "runtime_error"),
])
def test_default_fetch_avoids_duplicate_observations_and_keeps_other_transport_failures(
    fetch_request: FetchRequest,
    selected_get: bool,
    failure_type,
    wrapped: bool,
    kind: str,
) -> None:
    failure = failure_type("fetch failed")
    if wrapped:
        failure = FetchError(failure)

    class Http:
        @staticmethod
        def get(_url: str, **_kwargs: object) -> FetchedResponse:
            raise failure

        @staticmethod
        def post(_url: str, **_kwargs: object) -> FetchedResponse:
            raise failure

    failures: list[tuple[str, BaseException]] = []
    receipts = []
    host = {
        **capabilities(http=Http()),
        "urls.stage_fetch_failure": lambda url, error: failures.append((url, error)),
        "archive.stage_failure": lambda request, **evidence: receipts.append((request, evidence)),
    }
    state = UrlProcessState(_request(), fetch_request=fetch_request)

    with sdk_call(host), pytest.raises(type(failure), match="fetch failed"):
        run(fetch_url_hook(object(), state))

    assert failures == ([(fetch_request.url, failure)] if selected_get and kind == "runtime_error" else [])
    assert receipts == [(fetch_request, {"error_kind": kind, "error_message": "fetch failed", "response": None})]


@pytest.mark.parametrize("failure_type", (PackageCallCancelled, PackageCallTimedOut, PackageContractError))
def test_default_fetch_does_not_report_host_failures_as_transport_failure(failure_type):
    def cancelled(*_args, **_kwargs):
        raise failure_type("host stopped before transport")

    observed = []
    host = {"http.get": cancelled, "urls.stage_fetch_failure": lambda *args: observed.append(args)}
    state = UrlProcessState(_request(), fetch_request=FetchRequest(_request().url))
    with sdk_call(host), pytest.raises(failure_type):
        run(fetch_url_hook(object(), state))
    assert observed == []


def test_invalid_http_parameters_are_not_staged_as_transport_failure():
    import httpx
    from aichiver.infra.http import DirectHttpClient

    sent = []
    observed = []
    with httpx.Client(transport=httpx.MockTransport(lambda request: sent.append(request))) as client:
        direct = DirectHttpClient(client)
        host = {
            **capabilities(http=direct),
            "archive.stage_failure": lambda *args, **kwargs: observed.append((args, kwargs)),
            "urls.stage_fetch_failure": lambda *args: observed.append(args),
        }
        state = UrlProcessState(_request(), fetch_request=FetchRequest(
            _request().url, cookies=({"name": "session", "value": "v", "path": "relative"},),
        ))
        with direct.operation(None), sdk_call(host), pytest.raises(ValueError, match="cookie 0 path"):
            run(fetch_url_hook(object(), state))
    assert sent == []
    assert observed == []


def test_default_discovery_preserves_order_types_and_dependency_provenance() -> None:
    class Urls:
        def __init__(self) -> None:
            self.html: tuple[DiscoveredLinkReference, ...] = ()
            self.assets: list[UrlCandidate] = []

        def submit_discovered(
            self,
            links: tuple[DiscoveredLinkReference, ...],
        ) -> DiscoverySubmissionResult:
            self.html = links
            return DiscoverySubmissionResult(
                tuple(
                    UrlSubmissionResult("existing", item.url, url_id=index)
                    for index, item in enumerate(links, start=1)
                )
            )

        def submit_many(
            self, candidates: list[UrlCandidate]
        ) -> list[UrlSubmissionResult]:
            self.assets = candidates
            return [
                UrlSubmissionResult("existing", candidate.url, url_id=index)
                for index, candidate in enumerate(candidates, start=3)
            ]

    urls = Urls()
    host = capabilities(urls=urls)
    response = FetchedResponse(
        requested_url="https://example.com/path",
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=(
            b'<html><head><base href="../assets/">'
            b'<link rel="stylesheet" href="styles/site.css"></head><body>'
            b'<a href="article">Article</a>'
            b'<img src="images/hero.png">'
            b'<script src="/app.js"></script>'
            b'<iframe src="//embed.example/frame"></iframe>'
            b'<source src="media/video.mp4">'
            b'<video src="media/direct-video.mp4"></video>'
            b'<audio src="media/audio.mp3"></audio>'
            b'<track src="media/captions.vtt">'
            b'<embed src="documents/guide.pdf">'
            b'<area href="map/overview">'
            b'<a href="mailto:ignored@example.com">ignored</a>'
            b'<img src="data:image/gif;base64,ignored">'
            b"</body></html>"
        ),
        status_code=200,
        content_type="text/html; charset=utf-8",
        final_url="https://example.com/redirect/page.html",
    )
    with sdk_call(host):
        processed, _ = process_page(
            analysis_context(learning=_Learning()), ProcessUrlResult.completed(page=response),
        )

    assert processed.page is None
    assert [item.url for item in urls.html] == [
        "https://example.com/assets/styles/site.css",
        "https://example.com/assets/article",
        "https://example.com/assets/images/hero.png",
        "https://example.com/app.js",
        "https://embed.example/frame",
        "https://example.com/assets/media/video.mp4",
        "https://example.com/assets/media/direct-video.mp4",
        "https://example.com/assets/media/audio.mp3",
        "https://example.com/assets/media/captions.vtt",
        "https://example.com/assets/documents/guide.pdf",
        "https://example.com/assets/map/overview",
    ]
    assert [item.kind for item in urls.html] == [
        "resource", "page", "resource", "resource", "page", "resource", "resource",
        "resource", "resource", "attachment", "page",
    ]
    assert not urls.assets  # No discovery is submitted through an ungated API.
    assert [item.anchor_text for item in urls.html][1] == "Article"
    assert all(item.anchor_text == "" for item in urls.html if item.presentation_dependency)


def test_default_discovery_preserves_canonical_occurrences_for_host_scoring() -> None:
    from aichiver.packages.context.parent import OperationLearning

    class Urls:
        submitted: tuple[DiscoveredLinkReference, ...] = ()

        def submit_discovered(
            self,
            links: tuple[DiscoveredLinkReference, ...],
        ) -> DiscoverySubmissionResult:
            self.submitted = links
            return DiscoverySubmissionResult(
                tuple(
                    UrlSubmissionResult("inserted", item.url, url_id=index)
                    for index, item in enumerate(links, start=1)
                )
            )

    urls = Urls()
    repeated = b"".join(
        b'<a href="https://EXAMPLE.com:443/path#fragment">same</a>'
        for _index in range(1_025)
    )
    response = FetchedResponse(
        requested_url="https://example.com/path",
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=b"<html><body>" + repeated + b"</body></html>",
        status_code=200,
        content_type="text/html; charset=utf-8",
        final_url="https://example.com/path",
    )
    host = capabilities(urls=urls, learning=OperationLearning(None, None))
    with sdk_call(host):
        process_page(analysis_context(), ProcessUrlResult.completed(page=response))

    assert len(urls.submitted) == 1_025
    assert {item.url for item in urls.submitted} == {"https://example.com/path"}


@pytest.mark.parametrize("kind, content_type, effective_mime_type", [
    ("page", "application/json", None),
    (None, "text/html", None),
    (None, "application/xhtml+xml", None),
    (None, "application/octet-stream", "text/html"),
])
def test_page_processing_uses_one_kind_and_mime_gate(kind, content_type, effective_mime_type):
    from aichiver.crawl.analysis import process_page

    response = replace(
        _response(body=b'<a href="/next">Next</a>', content_type=content_type),
        url_kind=kind, effective_mime_type=effective_mime_type,
    )
    submitted = []
    result = ProcessUrlResult.completed(CaptureRef("get", 91), page=response)
    with sdk_call({
        "learning.status_lineage": lambda: LearningLineageSnapshot(),
        "urls.submit_discovered": lambda references: submitted.append(references),
    }):
        processed, extraction = process_page(analysis_context(), result)
    assert processed == replace(result, page=None)
    assert extraction is None
    assert len(submitted) == 1
    assert [reference.url for reference in submitted[0]] == ["https://example.com/next"]


@pytest.mark.parametrize("status, body, expected_targets", [
    (404, b'<p>Unavailable</p><a href="/next">Next</a>', []),
    (200, b'<p>verify you are human</p><a href="/next">Next</a>', ["https://example.com/next"]),
    (200, b" \t\n ", []),
])
def test_page_processing_keeps_discovery_but_skips_ineligible_learning(monkeypatch, status, body, expected_targets):
    from contextlib import contextmanager
    from aichiver.crawl.analysis import page_value, process_page

    def unwanted(*_args):
        pytest.fail("non-success, challenge and blank pages must not extract learning features")

    phases = []

    @contextmanager
    def observed(name):
        phases.append(name)
        yield

    monkeypatch.setattr(page_value, "extract_vocabulary_page_features", unwanted)
    response = replace(_response(body=body, content_type="text/html"), status_code=status)
    submitted = []
    with sdk_call({
        "urls.submit_discovered": lambda references: submitted.append(references),
    }):
        processed, extraction = process_page(
            analysis_context(learning=_Learning()), ProcessUrlResult.completed(page=response), observe=observed,
        )
    if status == 404:
        assert processed == ProcessUrlResult.failed("http_error", reason_code="http_404")
        assert extraction is None and submitted == [] and phases == []
        return
    assert processed == ProcessUrlResult.completed()
    assert extraction is None
    assert len(submitted) == 1
    assert [reference.url for reference in submitted[0]] == expected_targets
    assert phases == ["decode", "page_lineage", "link_extraction", "link_references", "link_submission"]


def test_same_target_occurrences_keep_their_own_anchor_text():
    document = (
        '<nav><a href="/story">Details</a></nav>'
        '<main><a href="/story#characters">Yumi and Sachiko character analysis</a></main>'
    )
    extracted = extract_document_references("https://example.com/", parse_html(document))
    references = [link for link, _ in _discovered_references(extracted.html_links, source_percentile=0.8)]
    assert references[0].url == references[1].url == "https://example.com/story"
    assert [item.anchor_text for item in references] == ["Details", "Yumi and Sachiko character analysis"]
    assert {item.source_percentile for item in references} == {0.8}


@pytest.mark.parametrize("html,kinds", [
    ('<img src="/same"><a href="/same">read</a>', ["resource", "page"]),
    ('<a href="/same">read</a><img src="/same">', ["page", "resource"]),
])
def test_discovery_order_spans_page_and_resource_kinds(html, kinds):
    extracted = extract_document_references("https://example.com/", parse_html(html))
    references = [link for link, _ in _discovered_references(extracted.ordered, source_percentile=0.8)]
    assert [item.kind for item in references] == kinds
    assert len({item.url for item in references}) == 1


def test_default_discovery_consumes_one_operation_keyword_snapshot() -> None:
    matcher = KeywordMatcherSnapshot(version="topic-keywords-v1-test", approved_terms=("watershed",))
    learning = _Learning(matcher=matcher)
    submitted = []
    response = _response(
        body=(
            b'<html><body><p>Watershed notes collect enough readable words for one page.</p>'
            b'<a href="/topic">Watershed notes</a><img src="/map.png" alt="Watershed map"></body></html>'
        ),
        content_type="text/html; charset=utf-8",
    )
    with sdk_call({"urls.submit_discovered": submitted.append}):
        process_page(analysis_context(learning=learning), ProcessUrlResult.completed(page=response))

    assert learning.lineage_calls == 1
    assert learning.observed[0].keyword_matches[0].term == "watershed"
    links = submitted[0]
    assert links[0].anchor_text == "Watershed notes"
    assert links[1].presentation_dependency and links[1].anchor_text == ""


def test_text_only_discovery_preserves_admission_inputs_without_context_walks(monkeypatch):
    from aichiver.parsing import links

    root = parse_html('<a href="/x">topic</a><img src="/img"><a download href="/x">file</a>')
    def project(evidence):
        extracted = links.extract_document_references("https://example.com", root, evidence=evidence)
        return _discovered_references(extracted.ordered, source_percentile=0.2)

    expected = project(True)
    def unwanted(*args, **kwargs):
        pytest.fail("admission only consumes reference text")

    for name in ("_context_evidence", "_link_dom_context", "_surrounding_text"):
        monkeypatch.setattr(links, name, unwanted)
    assert project("text") == expected


@pytest.mark.parametrize("unmatched_terms", [0, 256])
def test_page_value_stages_the_observed_prediction_and_passes_its_percentile(unmatched_terms: int) -> None:
    document = (
        "<html><body><article>River watershed research explains ecology "
        'while casino noise appears in this substantive report.</article><a href="/next">Next</a></body></html>'
    )
    matcher = KeywordMatcherSnapshot(
        version="topic-keywords-v1-test",
        primary_terms=("river",),
        approved_terms=(*(f"unused{index:03d}" for index in range(unmatched_terms)), "watershed"),
        negative_terms=("casino",),
    )
    prediction = LearningPrediction(0.65, epistemic=0.3, information=0.01, percentile=0.9, verify=True)
    learning = _Learning(matcher=matcher, prediction=prediction)
    staged, submitted = [], []
    response = _response(body=document.encode(), content_type="text/html; charset=utf-8")
    with sdk_call({"urls.stage_page_prediction": staged.append, "urls.submit_discovered": submitted.append}):
        processed, page = process_page(analysis_context(learning=learning), ProcessUrlResult.completed(page=response))

    assert processed == ProcessUrlResult.completed()
    assert page.extraction == learning.observed[0] == extract_vocabulary_page_features(document, matcher)
    assert page.extraction.keyword_score > 3
    assert page.prediction == prediction and staged == [prediction]
    assert submitted[0][0].source_percentile == 0.9


def test_unavailable_page_prediction_is_not_staged() -> None:
    document = (
        "<html><body><article>This stable substantive article contains enough "
        'readable words for a valid observation.</article><a href="/next">Next</a></body></html>'
    )
    submitted = []
    response = _response(body=document.encode(), content_type="text/html; charset=utf-8")
    with sdk_call({"urls.submit_discovered": submitted.append}) as host:
        processed, page = process_page(analysis_context(learning=_Learning()), ProcessUrlResult.completed(page=response))

    assert processed == ProcessUrlResult.completed()
    assert page is not None and not page.prediction.available
    assert submitted[0][0].source_percentile is None
    assert host.names() == ["urls.submit_discovered"]


def test_short_page_keeps_extraction_and_discovery_without_learning_observation() -> None:
    response = _response(body=b'<p>Tiny</p><a href="/next">Next</a>', content_type="text/html")
    submitted = []
    with sdk_call({"urls.submit_discovered": submitted.append}) as host:
        processed, page = process_page(analysis_context(learning=_Learning()), ProcessUrlResult.completed(page=response))

    assert processed == ProcessUrlResult.completed()
    assert page is not None and not page.extraction.has_sufficient_label_evidence
    assert [reference.url for reference in submitted[0]] == ["https://example.com/next"]
    assert submitted[0][0].source_percentile is None
    assert host.names() == ["urls.submit_discovered"]


def test_disabled_default_page_hook_skips_unconsumed_feature_extraction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aichiver.crawl.analysis import page_value

    class LearningContext:
        @staticmethod
        def status_lineage() -> LearningLineageSnapshot:
            return LearningLineageSnapshot()

    monkeypatch.setattr(
        page_value,
        "extract_vocabulary_page_features",
        lambda *_args, **_kwargs: pytest.fail(
            "disabled page learning extracted features"
        ),
    )
    monkeypatch.setattr(
        page_value, "looks_like_challenge",
        lambda *_args: pytest.fail("disabled page learning scanned page text"),
    )
    state = UrlProcessState(
        _request(),
        response=_response(
            body=(
                b"<html><body><article>This substantive disabled-learning "
                b"page contains enough readable words for feature extraction."
                b"</article></body></html>"
            ),
            content_type="text/html; charset=utf-8",
        ),
    )
    submitted = []
    with sdk_call({**capabilities(learning=LearningContext()),
                   "urls.submit_discovered": lambda references: submitted.append(references)}):
        processed, extraction = process_page(analysis_context(), ProcessUrlResult.completed(page=state.response))

    assert processed == ProcessUrlResult.completed()
    assert extraction is None
    assert submitted == [()]


def test_page_feature_failure_is_visible_and_keeps_processing(monkeypatch, caplog) -> None:
    from aichiver.crawl.analysis import page_value

    def fail(*_args):
        raise ValueError("feature extraction failed")

    monkeypatch.setattr(page_value, "extract_vocabulary_page_features", fail)
    state = UrlProcessState(
        _request(), response=_response(body=b"<article>A substantive page.</article>", content_type="text/html"),
    )
    submitted = []
    with sdk_call({"urls.submit_discovered": submitted.append}):
        processed, extraction = process_page(
            analysis_context(learning=_Learning()), ProcessUrlResult.completed(page=state.response),
        )
    assert processed == ProcessUrlResult.completed()
    assert extraction is None
    assert submitted == [()]
    assert "Page feature extraction failed" in caplog.text


def test_disabled_default_discovery_carries_no_learning_evidence() -> None:
    submitted = []
    response = _response(
        body=b'<html><body><a href="/next">Next page</a><img src="/image.png"></body></html>',
        content_type="text/html; charset=utf-8",
    )
    with sdk_call({"urls.submit_discovered": submitted.append}):
        process_page(analysis_context(learning=_Learning(frontier=None)), ProcessUrlResult.completed(page=response))

    assert len(submitted[0]) == 2
    assert all(item.source_percentile is None and item.anchor_text == "" for item in submitted[0])


def test_render_result_has_explicit_http_semantics() -> None:
    result = RenderResult.html("<h1>x</h1>")
    assert result.body == b"<h1>x</h1>"
    assert result.media_type == 'text/html; charset="utf-8"'
    with pytest.raises(ValueError):
        RenderResult(b"redirect", "text/plain", 302)
    with pytest.raises(ValueError):
        RenderResult(b"not empty", "text/plain", 204)
    assert RenderResult.empty(status_code=404).status_code == 404


def test_each_default_handler_gets_an_independent_chain() -> None:
    first = DefaultSiteScript()
    second = DefaultSiteScript()
    first.process_hooks.remove("response-postprocess")
    assert "response-postprocess" not in first.process_hooks.ids
    assert "response-postprocess" in second.process_hooks.ids


def test_hook_chain_freezes_on_first_execution() -> None:
    def done(script, state):
        del script
        return state

    chain = HookChain([("done", done)])
    script = DefaultSiteScript()
    script.process_hooks = chain

    assert run(script.process_url(_request())) == ProcessUrlResult.completed()
    assert chain.frozen is True
    with pytest.raises(HookContractError):
        chain.remove("done")


def test_hook_none_and_completed_short_circuit_are_contract_errors() -> None:
    for returned in (None, ProcessUrlResult.completed()):
        script = DefaultSiteScript()
        script.process_hooks = HookChain(
            [("invalid", lambda script, state, value=returned: value)]
        )
        with pytest.raises(HookContractError):
            run(script.process_url(_request()))


def test_default_archive_hook_prefers_conditional_capture_reuse() -> None:
    calls: list[str] = []
    response = _response()

    class Archive:
        def store(self, value, *, if_changed):
            assert value is response
            assert if_changed is True
            calls.append("conditional")
            return ArchiveStoreResult(CaptureRef("get", 12), created=False)

    state = UrlProcessState(_request())
    state.response = response

    with sdk_call(capabilities(archive=Archive())):
        returned = run(archive_response_hook(object(), state))

    assert returned is state
    assert state.capture_refs == [CaptureRef("get", 12)]
    assert calls == ["conditional"]


def test_artifact_read_is_available_through_the_sdk_host_call() -> None:
    from site_package_sdk import archive

    class Archive:
        def read_artifact(self, artifact_id):
            assert artifact_id == 42
            return b"\x00\xffsaved bytes"

    with sdk_call(capabilities(archive=Archive())):
        assert archive.read_artifact(42) == b"\x00\xffsaved bytes"


def test_default_render_always_returns_saved_representation_as_200() -> None:
    class Archive:
        def read(self, *, url, capture):
            assert url == "https://example.com/path"
            assert capture == CaptureRef("get", 11)
            return ArchiveReadResult(
                body=b"saved",
                content_type="application/octet-stream",
                status_code=204,
                final_url="https://example.com/final",
            )

    with sdk_call(capabilities(archive=Archive())):
        result = DefaultSiteScript().render(
            "https://example.com/path",
            CaptureRef("get", 11),
        )
    assert result == RenderResult(b"saved", "application/octet-stream", 200)
