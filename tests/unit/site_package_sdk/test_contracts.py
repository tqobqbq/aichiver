from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from site_package_sdk import (
    ArchiveReadResult,
    ArchiveStoreResult,
    CaptureRef,
    DefaultSiteScript,
    DiscoverySubmissionResult,
    FetchRequest,
    FetchedResponse,
    FeatureVector,
    HookChain,
    HookContractError,
    HtmlLinkReference,
    KeywordMatcherSnapshot,
    Learning,
    LearningDecisionPolicy,
    LearningLineageSnapshot,
    LearningPrediction,
    ProcessUrlRequest,
    ProcessUrlResult,
    RenderResult,
    UrlCandidate,
    UrlScoreState,
    UrlSubmissionResult,
    UrlProcessState,
)
from aichiver_site_package_sdk.defaults.archive import archive_response_hook
from aichiver_site_package_sdk.context_types import Urls
from aichiver_site_package_sdk.defaults.discovery import (
    decode_or_parse_hook,
    discover_links_hook,
)
from aichiver_site_package_sdk.defaults.fetch import fetch_url_hook
from aichiver_site_package_sdk.defaults.page_value import observe_page_value_hook
from aichiver.learning.discovery.features import FeatureNamespace
from aichiver.learning.discovery.link_features import hash_link_feature
from aichiver.learning.topic.features import extract_page_features
from aichiver.page_reward import PageRewardObservation, PageRewardSource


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
        uniform_exploration_probability=0.1,
        feedback_capacity=64,
    )


def test_public_learning_protocol_does_not_expose_capacity_leases() -> None:
    assert not hasattr(Learning, "reserve_fast_feedback")
    assert not hasattr(Learning, "cancel_fast_feedback")
    assert not hasattr(Learning, "commit_fast_feedback")


def test_public_urls_protocol_does_not_expose_page_reward_authority() -> None:
    assert not hasattr(Urls, "resolve_authoritative_page_reward")


def test_process_request_uses_full_signed_database_id_domain() -> None:
    request = ProcessUrlRequest(
        url="https://example.com/",
        url_id=-(2**31),
        apex_domain_id=0,
        apex_hostname="example.com",
    )
    assert request.url_id == -(2**31)
    with pytest.raises(TypeError):
        replace(request, url_id=True)
    with pytest.raises(ValueError):
        replace(request, apex_domain_id=2**31)
    with pytest.raises(ValueError, match="canonical"):
        replace(request, url="HTTPS://EXAMPLE.COM")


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


def test_process_result_enforces_all_field_combinations() -> None:
    assert ProcessUrlResult.completed().outcome == "completed"
    assert ProcessUrlResult.completed(page_reward=0.75).page_reward == 0.75
    assert ProcessUrlResult.completed(page_reward=1).page_reward == 1.0
    assert ProcessUrlResult.skipped("not-target").outcome == "skipped"
    assert (
        ProcessUrlResult.deferred("rate-limit", retry_after_seconds=30).outcome
        == "deferred"
    )
    with pytest.raises(ValueError):
        ProcessUrlResult("completed", reason_code="wrong")
    with pytest.raises(ValueError):
        ProcessUrlResult("skipped", reason_code="valid", retry_after_seconds=1)
    with pytest.raises(TypeError):
        ProcessUrlResult.deferred("wait", retry_after_seconds=True)
    with pytest.raises(ValueError):
        ProcessUrlResult.deferred("wait", retry_after_seconds=86_401)
    with pytest.raises(ValueError, match="only completed"):
        ProcessUrlResult("skipped", reason_code="policy", page_reward=0.5)
    for invalid_reward in (True, float("nan"), float("inf"), -0.01, 1.01):
        with pytest.raises((TypeError, ValueError)):
            ProcessUrlResult.completed(page_reward=invalid_reward)


def test_feature_vector_is_canonical_dimensioned_and_byte_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vector = FeatureVector((0, 7, FeatureVector.DIMENSION - 1))
    assert vector.indices == (0, 7, FeatureVector.DIMENSION - 1)
    assert FeatureVector(()) == FeatureVector(())

    with pytest.raises(TypeError, match="tuple"):
        FeatureVector([1, 2])  # type: ignore[arg-type]
    for invalid in ((True,), (-1,), (FeatureVector.DIMENSION,)):
        with pytest.raises((TypeError, ValueError)):
            FeatureVector(invalid)
    for invalid in ((1, 1), (2, 1)):
        with pytest.raises(ValueError, match="strictly increasing"):
            FeatureVector(invalid)
    with pytest.raises(ValueError, match="indices"):
        FeatureVector(tuple(range(FeatureVector.MAX_INDICES + 1)))

    monkeypatch.setattr(
        FeatureVector,
        "MAX_INDICES",
        FeatureVector.MAX_INDICES + 1,
    )
    with pytest.raises(ValueError, match="bytes"):
        FeatureVector(tuple(range((FeatureVector.MAX_BYTES // 4) + 1)))


def test_discovery_references_require_absolute_urls_and_exact_features() -> None:
    features = FeatureVector((1, 3))
    assert HtmlLinkReference("https://example.com/article", features).features is features
    for reference in (HtmlLinkReference,):
        with pytest.raises(ValueError, match="absolute"):
            reference("/relative", features)
        with pytest.raises(TypeError, match="FeatureVector"):
            reference("https://example.com/value", (1, 3))  # type: ignore[arg-type]


def test_learning_prediction_has_one_explicit_unavailable_state() -> None:
    unavailable = LearningPrediction.unavailable()
    assert unavailable.available is False
    assert unavailable.trust == 0.0

    available = LearningPrediction(
        expected_value=1,
        model_confidence=0.75,
        trust=0.25,
        model_lineage="lineage-1",
        feature_schema_version=4,
        calibration_contract="calibration-v1",
        served_update_counter=9,
    )
    assert available.available is True
    assert available.expected_value == 1.0
    assert available.trust == 0.25

    with pytest.raises(ValueError, match="unavailable"):
        LearningPrediction(
            expected_value=None,
            model_confidence=None,
            trust=0.1,
            model_lineage=None,
            feature_schema_version=None,
            calibration_contract=None,
            served_update_counter=None,
        )
    with pytest.raises(ValueError, match="complete"):
        LearningPrediction(
            expected_value=0.5,
            model_confidence=None,
            trust=0.0,
            model_lineage=None,
            feature_schema_version=4,
            calibration_contract="calibration-v1",
            served_update_counter=0,
        )
    for field, value in (
        ("expected_value", float("nan")),
        ("model_confidence", float("nan")),
        ("trust", float("inf")),
        ("feature_schema_version", True),
        ("served_update_counter", -1),
    ):
        values = {
            "expected_value": 0.5,
            "model_confidence": 0.75,
            "trust": 0.5,
            "model_lineage": "lineage-1",
            "feature_schema_version": 4,
            "calibration_contract": "calibration-v1",
            "served_update_counter": 0,
        }
        values[field] = value
        with pytest.raises((TypeError, ValueError)):
            LearningPrediction(**values)  # type: ignore[arg-type]


def test_discovery_submission_result_is_bounded_and_selects_one_accepted_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inserted = UrlSubmissionResult(
        "inserted",
        "https://example.com/inserted",
        url_id=1,
    )
    rejected = UrlSubmissionResult("rejected", "https://example.com/rejected")
    result = DiscoverySubmissionResult((inserted, rejected), selected_index=0)
    assert result.selected is inserted
    assert DiscoverySubmissionResult((rejected,)).selected is None

    with pytest.raises(TypeError, match="tuple"):
        DiscoverySubmissionResult([inserted])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="accepted"):
        DiscoverySubmissionResult((rejected,), selected_index=0)
    with pytest.raises((TypeError, ValueError)):
        DiscoverySubmissionResult((inserted,), selected_index=True)
    with pytest.raises(ValueError, match="submissions"):
        DiscoverySubmissionResult(
            (inserted,) * (DiscoverySubmissionResult.MAX_SUBMISSIONS + 1)
        )

    monkeypatch.setattr(
        DiscoverySubmissionResult,
        "MAX_CANONICAL_URL_BYTES",
        len(inserted.canonical_url.encode("utf-8")) - 1,
    )
    with pytest.raises(ValueError, match="canonical URLs"):
        DiscoverySubmissionResult((inserted,))


def test_nullable_one_hop_score_keeps_unknown_distinct_from_zero() -> None:
    unknown = UrlCandidate("https://example.com/unknown", one_hop_score=None)
    zero = UrlCandidate("https://example.com/zero", one_hop_score=0)
    assert unknown.one_hop_score is None
    assert zero.one_hop_score == 0

    state = UrlScoreState(
        url_id=7,
        score=10,
        topic_score=11,
        one_hop_score=None,
        uncertainty=12,
        score_version=0,
    )
    assert state.one_hop_score is None
    for invalid in (True, -(2**15) - 1, 2**15):
        with pytest.raises((TypeError, ValueError)):
            replace(unknown, one_hop_score=invalid)
        with pytest.raises((TypeError, ValueError)):
            replace(state, one_hop_score=invalid)


def test_learning_protocol_and_new_types_are_exported_by_public_facade() -> None:
    import aichiver_site_package_sdk as implementation
    import site_package_sdk as public

    exported = (
        "DiscoverySubmissionResult",
        "FeatureVector",
        "HtmlLinkReference",
        "KeywordMatcherSnapshot",
        "Learning",
        "LearningDecisionPolicy",
        "LearningFamilyLineage",
        "LearningLineageSnapshot",
        "LearningPrediction",
    )
    for name in exported:
        assert name in implementation.__all__
        assert name in public.__all__
        assert getattr(public, name) is getattr(implementation, name)
    assert not any(
        name in Learning.__dict__
        for name in ("record", "reset", "save", "update")
    )


def test_public_learning_policy_requires_high_value_dominance() -> None:
    values = {
        "mode": "training",
        "aggregate_top_k": 8,
        "aggregate_power": 1.000_001,
        "admission_threshold": 0.6,
        "admission_floor": 0.2,
        "cold_exploration": 0.9,
        "mature_exploration": 0.02,
        "uniform_exploration_probability": 0.1,
        "feedback_capacity": 64,
    }
    assert LearningDecisionPolicy(**values).aggregate_power > 1.0  # type: ignore[arg-type]
    values["aggregate_power"] = 1.0
    with pytest.raises(ValueError, match="greater than 1"):
        LearningDecisionPolicy(**values)  # type: ignore[arg-type]


def test_capture_ref_public_codec_is_lossless_and_namespace_explicit() -> None:
    value = CaptureRef("post", 9_007_199_254_740_993)
    encoded = value.to_public_json()
    assert encoded == {"kind": "post", "id": "9007199254740993"}
    assert CaptureRef.from_public_json(encoded) == value
    for invalid in (1, "01", "+1", " 1", "1.0", "1e1"):
        with pytest.raises((TypeError, ValueError)):
            CaptureRef.from_public_json({"kind": "get", "id": invalid})


def test_archive_store_result_requires_exact_capture_and_boolean() -> None:
    capture = CaptureRef("get", 7)
    assert ArchiveStoreResult(capture, created=True).capture == capture
    assert ArchiveStoreResult(capture, created=False).created is False
    with pytest.raises(TypeError, match="capture"):
        ArchiveStoreResult(object(), created=True)  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="created"):
        ArchiveStoreResult(capture, created=1)  # type: ignore[arg-type]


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
    context = SimpleNamespace(
        http=Http(),
        stage_fetch_observation=observations.append,
    )
    state = UrlProcessState(_request(), fetch_request=fetch_request)

    returned = fetch_url_hook(object(), context, state)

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
def test_default_fetch_stages_only_selected_frontier_get_failures(
    fetch_request: FetchRequest,
    expected_failures: int,
) -> None:
    failure = TimeoutError("fetch timeout")

    class Http:
        @staticmethod
        def get(_url: str, **_kwargs: object) -> FetchedResponse:
            raise failure

        @staticmethod
        def post(_url: str, **_kwargs: object) -> FetchedResponse:
            raise failure

    failures: list[tuple[str, BaseException]] = []
    context = SimpleNamespace(
        http=Http(),
        stage_fetch_failure=lambda url, error: failures.append((url, error)),
    )
    state = UrlProcessState(_request(), fetch_request=fetch_request)

    with pytest.raises(TimeoutError, match="fetch timeout"):
        fetch_url_hook(object(), context, state)

    assert len(failures) == expected_failures
    if failures:
        assert failures == [(fetch_request.url, failure)]


def test_default_discovery_splits_html_features_from_rule_scored_assets() -> None:
    class Urls:
        def __init__(self) -> None:
            self.html: tuple[HtmlLinkReference, ...] = ()
            self.assets: list[UrlCandidate] = []

        def submit_discovered_html(
            self,
            links: tuple[HtmlLinkReference, ...],
            *,
            source_page_score: int | None,
        ) -> DiscoverySubmissionResult:
            assert source_page_score is None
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
    context = SimpleNamespace(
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

    decode_or_parse_hook(object(), context, state)
    returned = discover_links_hook(object(), context, state)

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


def test_default_discovery_deduplicates_canonical_urls_before_batch_limit() -> None:
    class Urls:
        submitted: tuple[HtmlLinkReference, ...] = ()

        def submit_discovered_html(
            self,
            links: tuple[HtmlLinkReference, ...],
            *,
            source_page_score: int | None,
        ) -> DiscoverySubmissionResult:
            assert source_page_score is None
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

    context = SimpleNamespace(urls=urls, learning=object())
    decode_or_parse_hook(object(), context, state)
    discover_links_hook(object(), context, state)

    assert [item.url for item in urls.submitted] == ["https://example.com/path"]
    assert state.submission_results == [
        UrlSubmissionResult("inserted", "https://example.com/path", url_id=1)
    ]


def test_default_discovery_consumes_one_operation_keyword_snapshot() -> None:
    class Urls:
        html: tuple[HtmlLinkReference, ...] = ()
        assets: list[UrlCandidate] = []

        def submit_discovered_html(
            self,
            links: tuple[HtmlLinkReference, ...],
            *,
            source_page_score: int | None,
        ) -> DiscoverySubmissionResult:
            del source_page_score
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
    context = SimpleNamespace(urls=urls, learning=learning)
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

    decode_or_parse_hook(object(), context, state)
    discover_links_hook(object(), context, state)

    expected = hash_link_feature(
        FeatureNamespace.LEXICON,
        "anchor:approved:watershed",
    )
    assert learning.calls == 1
    assert expected in urls.html[0].features.indices
    assert urls.assets[0].score >= 10


def test_page_value_uses_operation_keywords_and_keeps_model_reward_private() -> None:
    document = (
        "<html><body><article>River watershed research explains ecology "
        "while casino noise appears in this substantive report.</article></body></html>"
    )
    matcher = KeywordMatcherSnapshot(
        version="topic-keywords-v1-test",
        primary_terms=("river",),
        approved_terms=("watershed",),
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
    context = SimpleNamespace(learning=learning, urls=urls)
    state = UrlProcessState(
        _request(),
        response=_response(
            body=document.encode(),
            content_type="text/html; charset=utf-8",
        ),
    )
    decode_or_parse_hook(object(), context, state)

    returned = observe_page_value_hook(object(), context, state)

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

    context = SimpleNamespace(learning=LearningContext(), urls=Urls())
    state = UrlProcessState(
        _request(),
        response=_response(
            body=document.encode(),
            content_type="text/html; charset=utf-8",
        ),
    )
    decode_or_parse_hook(object(), context, state)

    observe_page_value_hook(object(), context, state)

    assert state.page_reward == 0.4


def test_disabled_default_page_hook_skips_unconsumed_feature_extraction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aichiver_site_package_sdk.defaults import page_value

    class LearningContext:
        @staticmethod
        def status_lineage() -> LearningLineageSnapshot:
            return LearningLineageSnapshot()

    monkeypatch.setattr(
        page_value,
        "extract_page_features",
        lambda *_args, **_kwargs: pytest.fail(
            "disabled page learning extracted features"
        ),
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
    decode_or_parse_hook(object(), object(), state)

    returned = observe_page_value_hook(
        object(),
        SimpleNamespace(learning=LearningContext()),
        state,
    )

    assert returned is state
    assert state.page_features is None
    assert state.page_prediction is None


def test_disabled_default_discovery_uses_empty_link_features(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aichiver_site_package_sdk.defaults import discovery

    class LearningContext:
        @staticmethod
        def status_lineage() -> LearningLineageSnapshot:
            return LearningLineageSnapshot()

    class Urls:
        submitted: tuple[HtmlLinkReference, ...] = ()

        def submit_discovered_html(
            self,
            links: tuple[HtmlLinkReference, ...],
            *,
            source_page_score: int | None,
        ) -> DiscoverySubmissionResult:
            del source_page_score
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
    context = SimpleNamespace(learning=LearningContext(), urls=urls)
    state = UrlProcessState(
        _request(),
        response=_response(
            body=b'<html><body><a href="/next">Next page</a></body></html>',
            content_type="text/html; charset=utf-8",
        ),
    )
    decode_or_parse_hook(object(), context, state)

    discover_links_hook(object(), context, state)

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
    first.process_hooks.remove("page-value")
    assert "page-value" not in first.process_hooks.ids
    assert "page-value" in second.process_hooks.ids


def test_hook_chain_freezes_on_first_execution() -> None:
    def done(script, ctx, state):
        del script, ctx
        return state

    chain = HookChain([("done", done)])
    script = DefaultSiteScript()
    script.process_hooks = chain

    class Context:
        pass

    assert script.process_url(Context(), _request()) == ProcessUrlResult.completed()
    assert chain.frozen is True
    with pytest.raises(HookContractError):
        chain.remove("done")


def test_hook_state_replacement_cannot_change_operation_identity() -> None:
    def corrupt(script, ctx, state):
        del script, ctx
        changed = replace(state.request, url_id=8)
        return UrlProcessState(changed)

    script = DefaultSiteScript()
    script.process_hooks = HookChain([("corrupt", corrupt)])
    with pytest.raises(HookContractError, match="identity"):
        script.process_url(object(), _request())


def test_hook_none_and_completed_short_circuit_are_contract_errors() -> None:
    for returned in (None, ProcessUrlResult.completed()):
        script = DefaultSiteScript()
        script.process_hooks = HookChain(
            [("invalid", lambda script, ctx, state, value=returned: value)]
        )
        with pytest.raises(HookContractError):
            script.process_url(object(), _request())


def test_default_archive_hook_prefers_conditional_capture_reuse() -> None:
    calls: list[str] = []

    class Archive:
        def store_response_if_changed(self, response):
            assert response == _response()
            calls.append("conditional")
            return ArchiveStoreResult(CaptureRef("get", 12), created=False)

        def store_response(self, _response):
            raise AssertionError("unconditional archive path was used")

    class Context:
        archive = Archive()

    state = UrlProcessState(_request())
    state.response = _response()

    returned = archive_response_hook(object(), Context(), state)

    assert returned is state
    assert state.capture_refs == [CaptureRef("get", 12)]
    assert calls == ["conditional"]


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

    class Context:
        archive = Archive()

    result = DefaultSiteScript().render(
        Context(),
        "https://example.com/path",
        CaptureRef("get", 11),
    )
    assert result == RenderResult(b"saved", "application/octet-stream", 200)
