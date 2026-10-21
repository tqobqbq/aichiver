from __future__ import annotations

from unittest.mock import MagicMock

from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DataError

from site_package_sdk import UrlScoreConflict

from aichiver.api import operator
from aichiver.archive.persistence import latest_get_capture_id
from aichiver.crawl.learning.label_authority import PageLabelSource
from aichiver.crawl.learning.providers import (
    PageLabelChoice,
    PageLabelDecision,
    ProviderEvidence,
    ProviderProvenance,
)
from aichiver.crawl.learning.review import TopicReviewService
from aichiver.crawl.learning.review import PageEvidence, PageEvidenceUnavailable
from aichiver.crawl.learning.llm_labels import LLMPageLabelProvider
from aichiver.authoring.llm import LLMConfig, LLMResult, TurnMetrics
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.db.enums import PageDiscoveryLabel, TopicPageLabel
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
    TopicPageLabelRecord,
)
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.learning.topic.features import (
    PageFeatureExtraction,
    extract_page_features,
)
from aichiver.packages.context.parent import OperationLearning
from aichiver.packages.context.urls import DirectUrls
from aichiver.url_identity import path_digest


@pytest.mark.parametrize("change_capture", [False, True])
def test_llm_batch_persists_current_metadata_and_checks_capture(
    postgres_session_factory, tmp_path, monkeypatch, change_capture,
):
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    features = _page_features()
    monkeypatch.setattr(service, "page_evidence", lambda db, *, url_id, vocabulary: PageEvidence(latest_get_capture_id(db, url_id), features))
    calls = []

    def structured(request):
        calls.append(request)
        if change_capture:
            with postgres_session_factory.begin() as concurrent:
                concurrent.add(GetCapture(
                    id=124, url_id=10, artifact_id=1, content_type_code=1, http_status=200,
                ))
        return LLMResult(value={
            "direct": "weak", "discovery": "useful",
        }, metrics=TurnMetrics('codex', 'fake-model', 'low', 0.1))

    provider = LLMPageLabelProvider(
        config=LLMConfig("codex", "fake-model", "low"),
        vocabulary=lambda: KeywordMatcherSnapshot(version="test", primary_terms=("topic",)),
        authoring_cgroup_root=tmp_path / "cgroup", timeout_seconds=30,
        executor=SimpleNamespace(run=lambda scene, request, context, **kwargs: structured(request)),
    )
    with postgres_session_factory() as db:
        if change_capture:
            with pytest.raises(PageEvidenceUnavailable, match="evidence changed"):
                service.label_pages_with_provider(db, provider=provider, vocabulary=None, limit=5)
            assert db.query(TopicPageLabelRecord).count() == 0
        else:
            result = service.label_pages_with_provider(db, provider=provider, vocabulary=None, limit=5)
            assert result["persisted_count"] == 1
            current = db.query(TopicPageLabelRecord).one()
            assert current.confidence == 1.0
            assert current.discovery is PageDiscoveryLabel.USEFUL
            assert current.capture_id == 123
            assert current.source is PageLabelSource.LLM
            assert not hasattr(current, "feature_blob")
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
        assert not hasattr(persisted, "feature_blob")
        assert not hasattr(persisted, "evidence_json")


def test_later_valid_label_replaces_the_single_current_label(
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
        history = service.current_page_label(
            review_db,
            url_id=10,
        )

    assert history["label"]["id"] == human.id
    assert history["label"]["source"] == PageLabelSource.LLM.value
    assert history["label"]["id"] == llm.id
    assert history["label"]["source"] == PageLabelSource.LLM.value
    with postgres_session_factory() as readback:
        state = readback.get(GetUrlState, 10)
        assert state is not None
        assert (
            state.score,
            state.topic_score,
            state.one_hop_score,
            state.uncertainty,
            state.score_version,
        ) == (0, 0, None, 0, 2)
        assert readback.query(TopicPageLabelRecord).count() == 1


def test_new_capture_with_unknown_discovery_removes_previous_useful_projection(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    with postgres_session_factory() as db:
        service.record_page_label(
            db, url_id=10, expected_capture_id=123, features=_page_features(),
            decision=_page_decision(
                PageLabelChoice.IRRELEVANT, discovery=PageDiscoveryLabel.USEFUL,
            ),
        )
        state = db.get(GetUrlState, 10)
        assert (state.score, state.topic_score, state.discovery_score) == (50, 0, 100)

        db.add(GetCapture(id=124, url_id=10, artifact_id=1, content_type_code=1, http_status=200))
        db.commit()
        service.record_page_label(
            db, url_id=10, expected_capture_id=124, features=_page_features(),
            decision=_page_decision(PageLabelChoice.IRRELEVANT),
        )

    with postgres_session_factory() as db:
        state = db.get(GetUrlState, 10)
        assert (state.score, state.topic_score, state.discovery_score) == (0, 0, None)
        assert state.one_hop_score is None
        assert state.score_version == 2
        row = db.query(TopicPageLabelRecord).one()
        assert row.capture_id == 124
        assert row.discovery is PageDiscoveryLabel.UNKNOWN


def test_online_feedback_requires_the_current_capture_to_be_fast_feedback(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    calls = []

    def consume(url_id, features, decision):
        # A separate transaction observes the label: the callback follows COMMIT.
        with postgres_session_factory() as observer:
            current = observer.query(TopicPageLabelRecord).filter_by(url_id=url_id).one()
            assert current.label is decision.persistent_label
        calls.append((url_id, features, decision))

    service.bind_online_label(consume)
    with postgres_session_factory() as db:
        service.record_page_label(db, url_id=10, expected_capture_id=123,
            decision=_page_decision(PageLabelChoice.STRONG), features=_page_features())
        assert len(calls) == 1
        db.add(GetCapture(id=124, url_id=10, artifact_id=1, content_type_code=1, http_status=200))
        db.commit()
        service.record_page_label(db, url_id=10, expected_capture_id=124,
            decision=_page_decision(PageLabelChoice.WEAK), features=_page_features())
        assert len(calls) == 1
        current = db.query(TopicPageLabelRecord).one()
        assert current.label is TopicPageLabel.WEAK
        assert db.get(GetUrlState, 10).learning_capture_id == 123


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
        setup.add(SiteAiPackage(id=0))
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
                    learning_capture_id=123,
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
    discovery: PageDiscoveryLabel = PageDiscoveryLabel.UNKNOWN,
) -> PageLabelDecision:
    return PageLabelDecision(
        label=label,
        discovery=discovery,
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
