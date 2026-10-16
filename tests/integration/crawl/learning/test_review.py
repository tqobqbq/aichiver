from __future__ import annotations

from unittest.mock import MagicMock

from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DataError

from site_package_sdk import UrlScoreConflict

from aichiver.api import operator
from aichiver.crawl.learning.label_authority import PageLabelSource
from aichiver.crawl.learning.providers import (
    PageLabelChoice,
    PageLabelDecision,
    ProviderEvidence,
    ProviderProvenance,
)
from aichiver.crawl.learning.review import TopicReviewService
from aichiver.crawl.learning.review import PageEvidenceUnavailable
from aichiver.crawl.learning.llm_labels import LLMPageLabelProvider
from aichiver.authoring.llm import LLMConfig
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.db.enums import TopicPageLabel
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
    TopicPageLabelRecord,
)
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.learning.topic.features import (
    PageFeatureExtraction,
    decode_page_feature_vector,
    extract_page_features,
)
from aichiver.packages.context.parent import OperationLearning
from aichiver.packages.context.urls import DirectUrls
from aichiver.url_identity import path_digest


@pytest.mark.parametrize("change_capture", [False, True])
def test_manual_llm_batch_persists_weighted_immutable_evidence_with_capture_cas(
    postgres_session_factory, tmp_path, monkeypatch, change_capture,
):
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    features = _page_features()
    monkeypatch.setattr(service, "_page_features_from_state", lambda *args, **kwargs: features)
    calls = []

    def structured(request):
        calls.append(request)
        if change_capture:
            with postgres_session_factory.begin() as concurrent:
                concurrent.add(GetCapture(
                    id=124, url_id=10, artifact_id=1, content_type_code=1, http_status=200,
                ))
        return SimpleNamespace(value={
            "label": "weak", "confidence": 0.6, "reason_codes": ["partial_topic"],
            "evidence": [{"code": "primary_content", "excerpt": "Bounded current content."}],
        })

    provider = LLMPageLabelProvider(
        config=LLMConfig("codex", "fake-model", "low"),
        vocabulary=lambda: KeywordMatcherSnapshot(version="test", primary_terms=("topic",)),
        authoring_cgroup_root=tmp_path / "cgroup", timeout_seconds=30,
        adapter_factory=lambda *args: SimpleNamespace(run=structured, close=lambda: None),
    )
    with postgres_session_factory() as db:
        if change_capture:
            with pytest.raises(PageEvidenceUnavailable, match="evidence changed"):
                service.label_pages_with_provider(db, provider=provider, vocabulary=None, limit=5)
            assert db.query(TopicPageLabelRecord).count() == 0
        else:
            result = service.label_pages_with_provider(db, provider=provider, vocabulary=None, limit=5)
            assert result["persisted_count"] == 1
            example, = service.iter_page_model_rebuild_examples(db)
            assert example.sample_weight == 0.6
            assert example.features == features.vector
            assert example.source is PageLabelSource.LLM
            again = service.label_pages_with_provider(db, provider=provider, vocabulary=None, limit=5)
            assert again["processed_count"] == 0
    assert len(calls) == 1


def test_human_label_version_fences_a_stale_package_score_writer(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    features = _page_features()

    class Packages:
        @staticmethod
        def can_admit_many(**_kwargs):
            raise AssertionError("score updates must not route package code")

    with (
        postgres_session_factory() as package_db,
        postgres_session_factory() as review_db,
    ):
        urls = DirectUrls(
            package_db,
            packages=Packages(),
            learning=OperationLearning(None, None),
        )
        stale = urls.get_states((10,))[0]
        assert stale.score_version == 0

        label = TopicReviewService(storage=MagicMock()).record_page_label(
            review_db,
            url_id=10,
            decision=_page_decision(PageLabelChoice.STRONG),
            features=features,
            expected_capture_id=123,
        )
        assert label is not None

        with pytest.raises(UrlScoreConflict) as conflict:
            urls.update_scores(
                10,
                expected_score_version=stale.score_version,
                score=1,
                topic_score=2,
                one_hop_score=None,
                uncertainty=3,
            )
        package_db.rollback()

    assert conflict.value.current.score_version == 1
    with postgres_session_factory() as readback:
        state = readback.get(GetUrlState, 10)
        assert state is not None
        assert (state.score, state.topic_score, state.uncertainty) == (100, 100, 0)
        assert state.score_version == 1
        persisted = readback.query(TopicPageLabelRecord).one()
        assert persisted.label is TopicPageLabel.STRONG
        assert persisted.source is PageLabelSource.HUMAN
        assert (
            decode_page_feature_vector(bytes(persisted.feature_blob)) == features.vector
        )


def test_later_llm_label_is_appended_but_cannot_override_human_authority(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())

    with postgres_session_factory() as review_db:
        human = service.record_page_label(
            review_db,
            url_id=10,
            decision=_page_decision(PageLabelChoice.STRONG),
            features=_page_features(),
            expected_capture_id=123,
        )
        llm = service.record_page_label(
            review_db,
            url_id=10,
            decision=_page_decision(
                PageLabelChoice.IRRELEVANT,
                source=PageLabelSource.LLM,
            ),
            features=_page_features(),
            expected_capture_id=123,
        )

        assert human is not None
        assert llm is not None
        history = service.page_label_history(
            review_db,
            url_id=10,
            before=None,
            limit=10,
        )

    assert history["authoritative"]["id"] == human.id
    assert history["authoritative"]["source"] == PageLabelSource.HUMAN.value
    assert history["latest_append"]["id"] == llm.id
    assert history["latest_append"]["source"] == PageLabelSource.LLM.value
    with postgres_session_factory() as readback:
        state = readback.get(GetUrlState, 10)
        assert state is not None
        assert (
            state.score,
            state.topic_score,
            state.one_hop_score,
            state.uncertainty,
            state.score_version,
        ) == (100, 100, None, 0, 1)
        assert readback.query(TopicPageLabelRecord).count() == 2


def test_full_page_rebuild_stream_uses_latest_human_correction(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())

    with postgres_session_factory() as db:
        first_human = service.record_page_label(
            db,
            url_id=10,
            expected_capture_id=123,
            decision=_page_decision(PageLabelChoice.STRONG),
            features=_page_features(),
        )
        service.record_page_label(
            db,
            url_id=10,
            expected_capture_id=123,
            decision=_page_decision(
                PageLabelChoice.IRRELEVANT,
                source=PageLabelSource.LLM,
            ),
            features=_page_features(),
        )
        corrected_human = service.record_page_label(
            db,
            url_id=10,
            expected_capture_id=123,
            decision=_page_decision(PageLabelChoice.WEAK),
            features=_page_features(),
        )
        examples = tuple(service.iter_page_model_rebuild_examples(db, batch_size=1))

    assert first_human is not None
    assert corrected_human is not None
    assert len(examples) == 1
    assert examples[0].label_id == corrected_human.id
    assert examples[0].source is PageLabelSource.HUMAN
    assert examples[0].target == 0.4


def test_full_page_rebuild_stream_orders_signed_url_ids(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    with postgres_session_factory.begin() as setup:
        for url_id, capture_id in ((SIGNED_INT32_MIN, 124), (-1, 125)):
            setup.add(
                GetUrl(
                    id=url_id,
                    full_domain_id=1,
                    is_https=True,
                    path_digest=path_digest(f"/topic/{capture_id}"),
                    path=f"/topic/{capture_id}",
                )
            )
            setup.flush()
            setup.add_all(
                [
                    GetUrlState(
                        url_id=url_id,
                        score=70,
                        topic_score=80,
                        one_hop_score=None,
                        uncertainty=20,
                        score_version=0,
                    ),
                    GetCapture(
                        id=capture_id,
                        url_id=url_id,
                        artifact_id=1,
                        content_type_code=1,
                        http_status=200,
                    ),
                ]
            )
    service = TopicReviewService(storage=MagicMock())

    with postgres_session_factory() as db:
        for url_id, capture_id in ((10, 123), (-1, 125), (SIGNED_INT32_MIN, 124)):
            service.record_page_label(
                db,
                url_id=url_id,
                expected_capture_id=capture_id,
                decision=_page_decision(PageLabelChoice.STRONG),
                features=_page_features(),
            )
        examples = tuple(service.iter_page_model_rebuild_examples(db, batch_size=1))

    assert [example.url_id for example in examples] == [SIGNED_INT32_MIN, -1, 10]


def test_label_and_projection_roll_back_together_when_score_fence_is_exhausted(
    postgres_session_factory,
) -> None:
    _seed_review_subject(
        postgres_session_factory,
        score_version=SIGNED_INT32_MAX,
    )

    with postgres_session_factory() as review_db:
        with pytest.raises(DataError, match="integer out of range"):
            TopicReviewService(storage=MagicMock()).record_page_label(
                review_db,
                url_id=10,
                decision=_page_decision(PageLabelChoice.STRONG),
                features=_page_features(),
                expected_capture_id=123,
            )

    with postgres_session_factory() as readback:
        state = readback.get(GetUrlState, 10)
        assert state is not None
        assert (
            state.score,
            state.topic_score,
            state.one_hop_score,
            state.uncertainty,
            state.score_version,
        ) == (70, 80, None, 20, SIGNED_INT32_MAX)
        assert readback.query(TopicPageLabelRecord).count() == 0


def test_operator_score_reset_fails_atomically_at_version_limit(
    postgres_session_factory,
) -> None:
    _seed_review_subject(
        postgres_session_factory,
        score_version=SIGNED_INT32_MAX,
    )

    resets = []
    resources = SimpleNamespace(
        session_factory=postgres_session_factory,
        frontier_runner=SimpleNamespace(reset=lambda: resets.append(True)),
    )

    with pytest.raises(DataError, match="integer out of range"):
        operator._reset_topic(resources)

    assert resets == []

    with postgres_session_factory() as readback:
        state = readback.get(GetUrlState, 10)
        assert state is not None
        assert (state.score, state.topic_score, state.uncertainty) == (70, 80, 20)
        assert state.score_version == SIGNED_INT32_MAX


def _seed_review_subject(
    postgres_session_factory,
    *,
    score_version: int = 0,
) -> None:
    with postgres_session_factory.begin() as setup:
        setup.add(SiteAiPackage(id=0, is_active=True))
        setup.flush()
        setup.add(ApexDomain(id=1, apex_hostname="example.com"))
        setup.flush()
        setup.add(FullDomain(id=1, apex_domain_id=1, subdomain=None))
        setup.flush()
        setup.add(
            GetUrl(
                id=10,
                full_domain_id=1,
                is_https=True,
                path_digest=path_digest("/topic"),
                path="/topic",
            )
        )
        setup.flush()
        setup.add_all(
            [
                GetUrlState(
                    url_id=10,
                    score=70,
                    topic_score=80,
                    one_hop_score=None,
                    uncertainty=20,
                    score_version=score_version,
                ),
                GetCapture(
                    id=123,
                    url_id=10,
                    artifact_id=1,
                    content_type_code=1,
                    http_status=200,
                ),
            ]
        )


def _page_features() -> PageFeatureExtraction:
    return extract_page_features(
        "<main><p>Primary page content contains enough stable words for a "
        "bounded and reproducible integration review decision.</p></main>"
    )


def _page_decision(
    label: PageLabelChoice,
    *,
    source: PageLabelSource = PageLabelSource.HUMAN,
) -> PageLabelDecision:
    return PageLabelDecision(
        label=label,
        confidence=0.9,
        provenance=ProviderProvenance(
            source=source,
            provider="operator-ui" if source is PageLabelSource.HUMAN else "openai",
            model=None if source is PageLabelSource.HUMAN else "gpt-test",
            prompt_version="page-label-rubric-v1",
        ),
        reason_codes=("reviewed",),
        evidence=(
            ProviderEvidence(
                code="primary_content",
                excerpt="Bounded primary-content evidence.",
            ),
        ),
    )
