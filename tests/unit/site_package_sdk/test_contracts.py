from __future__ import annotations

from tests.helpers.sdk_host import analysis_context, run

from dataclasses import replace
from datetime import UTC, datetime
import math
from types import SimpleNamespace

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
    FeatureVector,
    HookChain,
    HookContractError,
    HtmlLinkReference,
    KeywordMatcherSnapshot,
    LearningDecisionPolicy,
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
from aichiver.crawl.analysis.discovery import (
    _html_references,
    decode_page,
    discover_links,
)
from site_package_sdk.defaults.fetch import fetch_url_hook
from aichiver.crawl.analysis.page_value import observe_page_value
from aichiver.learning.discovery.features import FeatureNamespace
from aichiver.learning.discovery.link_features import link_feature_index
from aichiver.learning.topic.features import extract_page_features
from aichiver.page_reward import PageRewardObservation, PageRewardSource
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


def _predicting_policy() -> LearningDecisionPolicy:
    return LearningDecisionPolicy(
        mode="training",
        aggregate_top_k=8,
        aggregate_power=4.0,
        admission_threshold=0.6,
        admission_floor=0.2,
        cold_exploration=0.9,
        mature_exploration=0.02,
        fast_feedback_probability=0.5,
        uniform_exploration_probability=0.1,
    )


def test_public_learning_functions_do_not_expose_capacity_leases() -> None:
    from site_package_sdk import learning

    for name in ("reserve_fast_feedback", "cancel_fast_feedback", "commit_fast_feedback"):
        assert not hasattr(learning, name)


def test_public_urls_functions_do_not_expose_page_reward_authority() -> None:
    from site_package_sdk import urls

    assert not hasattr(urls, "resolve_authoritative_page_reward")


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
        "FeatureVector",
        "HtmlLinkReference",
        "KeywordMatcherSnapshot",
        "LearningDecisionPolicy",
        "LearningFamilyLineage",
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


@pytest.mark.parametrize("probability", [0.0, math.nextafter(1.0, 0.0)])
def test_public_learning_policy_accepts_fast_feedback_below_one(
    probability: float,
) -> None:
    policy = replace(_predicting_policy(), fast_feedback_probability=probability)

    assert policy.fast_feedback_probability == probability


@pytest.mark.parametrize("probability", [0.0, 1.0])
def test_public_learning_policy_keeps_uniform_exploration_boundaries(
    probability: float,
) -> None:
    policy = replace(
        _predicting_policy(), uniform_exploration_probability=probability,
    )

    assert policy.uniform_exploration_probability == probability


def test_capture_ref_public_codec_is_lossless_and_namespace_explicit() -> None:
    value = CaptureRef("post", 9_007_199_254_740_993)
    encoded = value.to_public_json()
    assert encoded == {"kind": "post", "id": "9007199254740993"}
    assert CaptureRef.from_public_json(encoded) == value
    for invalid in (1, "01", "+1", " 1", "1.0", "1e1"):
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
    ("fetch_request", "expected_failures"),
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
@pytest.mark.parametrize("wrapped", [False, True])
def test_default_fetch_stages_only_selected_frontier_get_failures(
    fetch_request: FetchRequest,
    expected_failures: int,
    wrapped: bool,
) -> None:
    failure = FetchError(httpx.ReadTimeout("fetch timeout")) if wrapped else TimeoutError("fetch timeout")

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

    with sdk_call(host), pytest.raises(type(failure), match="fetch timeout"):
        run(fetch_url_hook(object(), state))

    assert len(failures) == expected_failures
    assert receipts == [(fetch_request, {"error_kind": "timeout", "error_message": "fetch timeout", "response": None})]
    if failures:
        assert failures == [(fetch_request.url, failure)]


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
        host = {
            **capabilities(http=DirectHttpClient(client)),
            "urls.stage_fetch_failure": lambda *args: observed.append(args),
        }
        state = UrlProcessState(_request(), fetch_request=FetchRequest(
            _request().url, cookies=({"name": "session", "value": "v", "path": "relative"},),
        ))
        with sdk_call(host), pytest.raises(ValueError, match="cookie 0 path"):
            run(fetch_url_hook(object(), state))
    assert sent == []
    assert observed == []


def test_default_discovery_splits_html_features_from_rule_scored_assets() -> None:
    class Urls:
        def __init__(self) -> None:
            self.html: tuple[HtmlLinkReference, ...] = ()
            self.assets: list[UrlCandidate] = []

        def submit_discovered_html(
            self,
            links: tuple[HtmlLinkReference, ...],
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
    host = capabilities(
        urls=urls,
        learning=SimpleNamespace(
            status_lineage=lambda: LearningLineageSnapshot(
                decision_policy=_predicting_policy()
            )
        ),
    )
    response = FetchedResponse(
        requested_url="https://example.com/path",
        request_method="GET",
        request_body=None,
        request_content_type=None,
        body=(
            b'<html><head><base href="../assets/">'
            b'<link href="styles/site.css"></head><body>'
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
    state = UrlProcessState(_request(), response=response)

    decode_page(analysis_context(), state)
    with sdk_call(host):
        returned = discover_links(analysis_context(), state)

    assert returned is state
    assert [item.url for item in urls.html] == [
        "https://example.com/assets/article",
        "https://example.com/assets/map/overview",
    ]
    assert all(item.features.indices for item in urls.html)
    assert [candidate.url for candidate in urls.assets] == [
        "https://example.com/assets/styles/site.css",
        "https://example.com/assets/images/hero.png",
        "https://example.com/app.js",
        "https://embed.example/frame",
        "https://example.com/assets/media/video.mp4",
        "https://example.com/assets/media/direct-video.mp4",
        "https://example.com/assets/media/audio.mp3",
        "https://example.com/assets/media/captions.vtt",
        "https://example.com/assets/documents/guide.pdf",
    ]
    assert all(candidate.one_hop_score is None for candidate in urls.assets)
    assert all(candidate.uncertainty == 0 for candidate in urls.assets)
    assert state.submission_results == [
        *[
            UrlSubmissionResult("existing", item.url, url_id=index)
            for index, item in enumerate(urls.html, start=1)
        ],
        *[
            UrlSubmissionResult("existing", item.url, url_id=index)
            for index, item in enumerate(urls.assets, start=3)
        ],
    ]


def test_default_discovery_preserves_canonical_occurrences_for_host_scoring() -> None:
    class Urls:
        submitted: tuple[HtmlLinkReference, ...] = ()

        def submit_discovered_html(
            self,
            links: tuple[HtmlLinkReference, ...],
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
    state = UrlProcessState(_request(), response=response)

    host = capabilities(urls=urls, learning=object())
    decode_page(analysis_context(), state)
    with sdk_call(host):
        discover_links(analysis_context(), state)

    assert len(urls.submitted) == 1_025
    assert {item.url for item in urls.submitted} == {"https://example.com/path"}
    assert len(state.submission_results) == 1_025


def test_same_target_occurrences_keep_their_own_context_features():
    document = (
        '<nav><a href="/story">Details</a></nav>'
        '<main><a href="/story#characters">Yumi and Sachiko character analysis</a></main>'
    )
    extracted = extract_document_references("https://example.com/", document)
    references = _html_references(
        extracted.html_links, source_page_score=80, matcher=None, extract_features=True,
    )
    assert len(references) == 2
    assert references[0].url == references[1].url == "https://example.com/story"
    assert references[0].features.indices != references[1].features.indices


def test_default_discovery_consumes_one_operation_keyword_snapshot() -> None:
    class Urls:
        html: tuple[HtmlLinkReference, ...] = ()
        assets: list[UrlCandidate] = []

        def submit_discovered_html(
            self,
            links: tuple[HtmlLinkReference, ...],
        ) -> DiscoverySubmissionResult:
            self.html = links
            return DiscoverySubmissionResult(
                tuple(
                    UrlSubmissionResult("inserted", item.url, url_id=index)
                    for index, item in enumerate(links, start=1)
                )
            )

        def submit_many(
            self,
            candidates: list[UrlCandidate],
        ) -> list[UrlSubmissionResult]:
            self.assets = candidates
            return [
                UrlSubmissionResult("inserted", item.url, url_id=index)
                for index, item in enumerate(candidates, start=10)
            ]

    class LearningStatus:
        calls = 0

        def status_lineage(self) -> LearningLineageSnapshot:
            self.calls += 1
            return LearningLineageSnapshot(
                decision_policy=_predicting_policy(),
                keyword_matcher=KeywordMatcherSnapshot(
                    version="topic-keywords-v1-test",
                    approved_terms=("watershed",),
                )
            )

    urls = Urls()
    learning = LearningStatus()
    host = capabilities(urls=urls, learning=learning)
    state = UrlProcessState(
        _request(),
        response=_response(
            body=(
                b'<html><body><a href="/topic">Watershed notes</a>'
                b'<img src="/map.png" alt="Watershed map"></body></html>'
            ),
            content_type="text/html; charset=utf-8",
        ),
    )

    decode_page(analysis_context(), state)
    with sdk_call(host):
        discover_links(analysis_context(), state)

    expected = link_feature_index(
        FeatureNamespace.LEXICON,
        "anchor:approved:watershed",
    )
    assert learning.calls == 1
    assert expected in urls.html[0].features.indices
    assert urls.assets[0].score >= 10


@pytest.mark.parametrize("unmatched_terms", [0, 256])
def test_page_value_uses_operation_keywords_and_keeps_model_reward_private(
    unmatched_terms: int,
) -> None:
    document = (
        "<html><body><article>River watershed research explains ecology "
        "while casino noise appears in this substantive report.</article></body></html>"
    )
    matcher = KeywordMatcherSnapshot(
        version="topic-keywords-v1-test",
        primary_terms=("river",),
        approved_terms=(
            *(f"unused{index:03d}" for index in range(unmatched_terms)),
            "watershed",
        ),
        negative_terms=("casino",),
    )
    expected = FeatureVector(
        extract_page_features(
            document,
            approved_terms=("river", "watershed"),
            negative_terms=("casino",),
        ).vector.indices
    )
    prediction = LearningPrediction(
        expected_value=0.65,
        model_confidence=0.6,
        trust=0.7,
        model_lineage="page-v1",
        feature_schema_version=1,
        calibration_contract="calibration-v1",
        served_update_counter=3,
        class_probabilities=(0.45, 0.2, 0.35),
        base_class_probabilities=(0.45, 0.2, 0.35),
    )

    class LearningContext:
        status_calls = 0

        def status_lineage(self) -> LearningLineageSnapshot:
            self.status_calls += 1
            return LearningLineageSnapshot(
                decision_policy=_predicting_policy(),
                keyword_matcher=matcher,
            )

        def predict_page(self, features: FeatureVector) -> LearningPrediction:
            assert features == expected
            return prediction

    class Urls:
        staged: PageRewardObservation | None = None

        def stage_page_reward_observation(
            self,
            page_prediction: LearningPrediction,
        ) -> PageRewardObservation | None:
            self.staged = PageRewardObservation.from_page_prediction(
                page_prediction
            )
            return self.staged

    learning = LearningContext()
    urls = Urls()
    host = capabilities(learning=learning, urls=urls)
    state = UrlProcessState(
        _request(),
        response=_response(
            body=document.encode(),
            content_type="text/html; charset=utf-8",
        ),
    )
    decode_page(analysis_context(), state)

    with sdk_call(host):
        returned = observe_page_value(analysis_context(), state)

    assert returned is state
    assert state.page_features == expected
    assert state.page_prediction == prediction
    assert state.page_reward is None
    assert urls.staged is not None
    assert urls.staged.source is PageRewardSource.PAGE_MODEL
    assert learning.status_calls == 1


def test_page_value_exposes_only_authoritative_reward() -> None:
    document = (
        "<html><body><article>This stable substantive article contains enough "
        "readable words for a valid observation.</article></body></html>"
    )
    prediction = LearningPrediction.unavailable()
    authoritative = PageRewardObservation(
        value=0.4,
        trust=0.8,
        source=PageRewardSource.HUMAN,
        authority_label_id=12,
    )

    class LearningContext:
        def status_lineage(self) -> LearningLineageSnapshot:
            return LearningLineageSnapshot(
                decision_policy=_predicting_policy()
            )

        def predict_page(self, _features: FeatureVector) -> LearningPrediction:
            return prediction

    class Urls:
        def stage_page_reward_observation(
            self,
            page_prediction: LearningPrediction,
        ) -> PageRewardObservation:
            assert page_prediction == prediction
            return authoritative

    host = capabilities(learning=LearningContext(), urls=Urls())
    state = UrlProcessState(
        _request(),
        response=_response(
            body=document.encode(),
            content_type="text/html; charset=utf-8",
        ),
    )
    decode_page(analysis_context(), state)

    with sdk_call(host):
        observe_page_value(analysis_context(), state)

    assert state.page_reward == 0.4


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
    decode_page(analysis_context(), state)

    with sdk_call(capabilities(learning=LearningContext())):
        returned = observe_page_value(analysis_context(), state)

    assert returned is state
    assert state.page_features is None
    assert state.page_prediction is None


def test_disabled_default_discovery_uses_empty_link_features(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aichiver.crawl.analysis import discovery

    class LearningContext:
        @staticmethod
        def status_lineage() -> LearningLineageSnapshot:
            return LearningLineageSnapshot()

    class Urls:
        submitted: tuple[HtmlLinkReference, ...] = ()

        def submit_discovered_html(
            self,
            links: tuple[HtmlLinkReference, ...],
        ) -> DiscoverySubmissionResult:
            self.submitted = links
            return DiscoverySubmissionResult(
                tuple(
                    UrlSubmissionResult("inserted", item.url, url_id=index)
                    for index, item in enumerate(links, start=1)
                )
            )

    monkeypatch.setattr(
        discovery,
        "extract_html_link_features",
        lambda *_args, **_kwargs: pytest.fail(
            "disabled link learning extracted features"
        ),
    )
    urls = Urls()
    host = capabilities(learning=LearningContext(), urls=urls)
    state = UrlProcessState(
        _request(),
        response=_response(
            body=b'<html><body><a href="/next">Next page</a></body></html>',
            content_type="text/html; charset=utf-8",
        ),
    )
    decode_page(analysis_context(), state)

    with sdk_call(host):
        discover_links(analysis_context(), state)

    assert len(urls.submitted) == 1
    assert urls.submitted[0].features == FeatureVector(())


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
