from __future__ import annotations

from unittest.mock import MagicMock
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

from types import SimpleNamespace

import pytest
from migagent import AdapterResult, default_profile
from sqlalchemy.exc import DataError

from site_package_sdk import UrlScoreConflict

from aichiver.api import operator
from aichiver.archive.persistence import latest_get_capture_id
from aichiver.crawl.learning.label_authority import PageLabelSource
from aichiver.crawl.learning.providers import (
    PageLabelChoice,
    PageLabelDecision,
    ProviderDecisionError,
    ProviderProvenance,
)
from aichiver.crawl.learning.review import TopicReviewService
from aichiver.crawl.learning.review import PageEvidence, PageEvidenceUnavailable
from aichiver.crawl.learning.llm_labels import LLMPageLabelProvider
from aichiver.authoring.execution import SceneExecutor
from aichiver.authoring.execution_policy import default_execution_policy
from aichiver.authoring.llm import AuthoringProcessCancelled
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.db.enums import LabelArm, PageDiscoveryLabel, TopicPageLabel
from aichiver.crawl.learning.label_sampler import LabelSampler
from aichiver.learning.policy import load_topic_learning_policy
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
from tests.helpers.crawl import extract_page_features
from aichiver.learning.topic.features import (
    PageFeatureExtraction,
)
from aichiver.packages.context.parent import OperationLearning
from aichiver.packages.context.urls import DirectUrls
from aichiver.url_identity import path_digest


def test_review_query_excludes_suppressed_urls_before_pagination(postgres_session_factory):
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    with postgres_session_factory() as db:
        page, _ = service._review_page(db, limit=1, after=None, unlabeled_only=False)
        assert [row[0].id for row in page] == [10]
        db.get(GetUrlState, 10).suppression_reason = "operator-policy"
        db.commit()
        assert service._review_page(db, limit=1, after=None, unlabeled_only=False) == ([], None)


def test_sampler_skips_paid_call_for_current_human_label(postgres_session_factory, tmp_path):
    _seed_review_subject(postgres_session_factory)
    with postgres_session_factory.begin() as db:
        db.add(TopicPageLabelRecord(url_id=10, capture_id=123, source=PageLabelSource.HUMAN,
                                    provider="human", prompt_version="human", arm=LabelArm.MANUAL, propensity=1))
    provider = MagicMock()
    sampler = LabelSampler(
        learning=MagicMock(convergence_metrics=lambda: (0, 1.0)), review=MagicMock(),
        sessions=postgres_session_factory, provider=provider,
        policy=load_topic_learning_policy().labeling, checkpoint_path=tmp_path / "sampling.json",
    )
    try:
        pending = SimpleNamespace(
            url_id=10, capture_id=123, arm=LabelArm.VALUE, prediction=MagicMock(), propensity=1, apex_id=1,
        )
        sampler._label(pending)
        provider.label.assert_not_called()
        assert sampler.status_snapshot()["counts"]["outcome_human_label_current"] == 1
        with postgres_session_factory.begin() as db:
            db.get(TopicPageLabelRecord, 10).capture_id = 122
        assert sampler._skip_reason(pending) is None
        pending.capture_id = 122
        assert sampler._skip_reason(pending) == "stale"
    finally:
        sampler.close()


@pytest.mark.parametrize("change_capture", [False, True])
def test_llm_batch_persists_current_metadata_and_checks_capture(
    postgres_session_factory, tmp_path, monkeypatch, change_capture,
):
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    features = _page_features()
    monkeypatch.setattr(service, "page_evidence", lambda db, *, url_id, vocabulary: PageEvidence(latest_get_capture_id(db, url_id), features))
    calls = []

    class Adapter:
        def run(self, request, profile, **kwargs):
            calls.append(request)
            if change_capture:
                with postgres_session_factory.begin() as concurrent:
                    concurrent.add(GetCapture(
                        id=124, url_id=10, artifact_id=1, content_type_code=1, http_status=200,
                    ))
            return AdapterResult(status="succeeded", model_invoked=True,
                                 structured_output={"direct": "weak", "discovery": "useful"})

    policy = default_execution_policy()
    profile = default_profile("openai_responses", id="label-http")
    policy.configuration.profiles.append(profile)
    policy.configuration.scenes["manual_labels"].profiles = [profile.id]
    provider = LLMPageLabelProvider(
        vocabulary=lambda: KeywordMatcherSnapshot(version="test", primary_terms=("topic",)),
        authoring_cgroup_root=tmp_path / "cgroup",
        executor=SceneExecutor(lambda: policy, adapter_factory=lambda _name: Adapter(), run_root=tmp_path / "runs"),
    )
    with postgres_session_factory() as db:
        result = service.label_pages_with_provider(db, provider=provider, vocabulary=None, limit=5)
        if change_capture:
            assert result["skipped_evidence_changed_count"] == 1
            assert result["persisted_count"] == 0
            assert db.query(TopicPageLabelRecord).count() == 0
        else:
            assert result["persisted_count"] == 1
            current = db.query(TopicPageLabelRecord).one()
            assert current.discovery is PageDiscoveryLabel.USEFUL
            assert current.capture_id == 123
            assert current.source is PageLabelSource.LLM
            assert not hasattr(current, "feature_blob")
            again = service.label_pages_with_provider(db, provider=provider, vocabulary=None, limit=5)
            assert again == {
                "persisted_count": 0, "abstained_count": 0, "cancelled_count": 0, "failed_count": 0, "human_label_kept_count": 0,
                "skipped_no_evidence_count": 0, "skipped_input_limit_count": 0,
                "skipped_evidence_changed_count": 0, "next_cursor": None,
            }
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
            )
        package_db.rollback()

    assert conflict.value.current.score_version == 1
    with postgres_session_factory() as readback:
        state = readback.get(GetUrlState, 10)
        assert state is not None
        assert (state.score, state.score_version) == (100, 1)
        persisted = readback.query(TopicPageLabelRecord).one()
        assert persisted.label is TopicPageLabel.STRONG
        assert persisted.source is PageLabelSource.HUMAN
        assert not hasattr(persisted, "feature_blob")
        assert not hasattr(persisted, "evidence_json")


def test_response_correction_rejects_inflight_label_even_without_a_new_capture(postgres_session_factory):
    _seed_review_subject(postgres_session_factory)
    with postgres_session_factory.begin() as db:
        state = db.get(GetUrlState, 10)
        state.response_kind = "attachment"
        state.learning_capture_id = None
    updates = []
    outcomes = []
    service = TopicReviewService(storage=MagicMock())
    service.bind_online_label(lambda *args, **kwargs: updates.append(args))
    with postgres_session_factory() as db:
        with pytest.raises(PageEvidenceUnavailable, match="response type changed"):
            service.record_page_label(
                db, url_id=10, expected_capture_id=123, features=_page_features(),
                decision=replace(_page_decision(PageLabelChoice.STRONG), on_outcome=outcomes.append),
            )
        assert db.query(TopicPageLabelRecord).count() == 0
        assert latest_get_capture_id(db, 10) == 123
    assert not updates
    assert outcomes == [{"outcome": "discarded", "reason": "response_not_page", "error_kind": "PageEvidenceUnavailable"}]


def test_same_capture_human_wins_but_new_capture_llm_replaces_current_label(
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
        assert llm is None
        assert review_db.query(TopicPageLabelRecord).one().source is PageLabelSource.HUMAN
        assert review_db.get(GetUrlState, 10).score_version == 1
        original_id = human.url_id
        review_db.add(GetCapture(id=124, url_id=10, artifact_id=1, content_type_code=1, http_status=200))
        review_db.commit()
        llm = service.record_page_label(
            review_db, url_id=10, expected_capture_id=124, features=_page_features(),
            decision=_page_decision(PageLabelChoice.IRRELEVANT, source=PageLabelSource.LLM),
        )
        assert llm is not None and llm.url_id == original_id
        assert llm.source is PageLabelSource.LLM and llm.capture_id == 124
    with postgres_session_factory() as readback:
        state = readback.get(GetUrlState, 10)
        assert state is not None
        assert (state.score, state.score_version) == (0, 2)
        assert readback.query(TopicPageLabelRecord).count() == 1


def test_inflight_llm_batch_keeps_concurrent_human_label_and_does_not_train_it(
    postgres_session_factory, monkeypatch,
) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    features = _page_features()
    monkeypatch.setattr(service, "page_evidence", lambda db, **kw: PageEvidence(123, features))
    entered, release = Event(), Event()
    outcomes, updates = [], []
    service.bind_online_label(lambda _features, label, _arm, **_kwargs: updates.append(label))

    def label(request):
        assert request.capture_id == 123
        entered.set()
        assert release.wait(5)
        return replace(_page_decision(PageLabelChoice.IRRELEVANT, source=PageLabelSource.LLM), on_outcome=outcomes.append)

    def run_batch():
        with postgres_session_factory() as db:
            return service.label_pages_with_provider(db, provider=SimpleNamespace(label=label, concurrency_limit=lambda: 1),
                                                     vocabulary=None, limit=5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(run_batch)
        try:
            assert entered.wait(5)
            with postgres_session_factory() as db:
                human = service.record_human_label(db, url_id=10, capture_id=123, label=PageLabelChoice.STRONG,
                                                  discovery=PageDiscoveryLabel.USEFUL, vocabulary=None)
                assert human["source"] == "human"
        finally:
            release.set()
        result = pending.result(timeout=5)
    assert result["human_label_kept_count"] == 1
    assert result["persisted_count"] == result["abstained_count"] == 0
    assert updates == ["strong"]
    assert outcomes == [{"outcome": "discarded", "reason": "human_label_current"}]
    with postgres_session_factory() as db:
        row = db.query(TopicPageLabelRecord).one()
        state = db.get(GetUrlState, 10)
        assert (row.source, row.label, row.discovery) == (PageLabelSource.HUMAN, TopicPageLabel.STRONG, PageDiscoveryLabel.USEFUL)
        assert (state.score, state.score_version) == (100, 1)


@pytest.mark.parametrize("change", ["capture", "response_kind", "cancelled"])
def test_manual_batch_skipped_item_does_not_abort_other_labels(postgres_session_factory, monkeypatch, change) -> None:
    _seed_review_subject(postgres_session_factory)
    _add_review_subject(postgres_session_factory, url_id=11, capture_id=124)
    service = TopicReviewService(storage=MagicMock())
    features = _page_features()
    monkeypatch.setattr(service, "page_evidence", lambda db, *, url_id, vocabulary: PageEvidence(latest_get_capture_id(db, url_id), features))

    def label(request):
        if request.url_id == 10:
            if change == "cancelled":
                raise AuthoringProcessCancelled("stopped from the panel")
            with postgres_session_factory.begin() as db:
                if change == "capture":
                    db.add(GetCapture(id=125, url_id=10, artifact_id=1, content_type_code=1, http_status=200))
                else:
                    db.get(GetUrlState, 10).response_kind = "attachment"
        return _page_decision(PageLabelChoice.WEAK, source=PageLabelSource.LLM)

    with postgres_session_factory() as db:
        result = service.label_pages_with_provider(db, provider=SimpleNamespace(label=label, concurrency_limit=lambda: 1),
                                                  vocabulary=None, limit=5)
    assert result["persisted_count"] == 1
    assert result["cancelled_count"] == int(change == "cancelled")
    assert result["skipped_evidence_changed_count"] == int(change != "cancelled")
    with postgres_session_factory() as db:
        assert db.query(TopicPageLabelRecord).one().url_id == 11
        assert db.get(GetUrlState, 10).score_version == 0
        assert db.get(GetUrlState, 11).score_version == 1


def test_manual_batch_provider_failure_leaves_earlier_commits(postgres_session_factory, monkeypatch) -> None:
    _seed_review_subject(postgres_session_factory)
    _add_review_subject(postgres_session_factory, url_id=11, capture_id=124)
    service = TopicReviewService(storage=MagicMock())
    features = _page_features()
    monkeypatch.setattr(service, "page_evidence", lambda db, *, url_id, vocabulary: PageEvidence(latest_get_capture_id(db, url_id), features))

    def label(request):
        if request.url_id == 11:
            raise ProviderDecisionError("provider unavailable")
        return _page_decision(PageLabelChoice.WEAK, source=PageLabelSource.LLM)

    with postgres_session_factory() as db:
        batch = service.label_pages_with_provider(
            db, provider=SimpleNamespace(label=label, concurrency_limit=lambda: 1), vocabulary=None, limit=5,
        )
        assert batch["failed_count"] == 1 and batch["persisted_count"] == 1
    with postgres_session_factory() as db:
        row = db.query(TopicPageLabelRecord).one()
        assert row.url_id == 10 and row.source is PageLabelSource.LLM
        assert db.get(GetUrlState, 10).score_version == 1
        assert db.get(GetUrlState, 11).score_version == 0


def test_queue_keeps_llm_labels_but_manual_batch_excludes_all_current_labels(postgres_session_factory) -> None:
    _seed_review_subject(postgres_session_factory)
    _add_review_subject(postgres_session_factory, url_id=11, capture_id=124)
    service = TopicReviewService(storage=MagicMock())
    with postgres_session_factory() as db:
        service.record_page_label(db, url_id=10, expected_capture_id=123, features=_page_features(),
                                  decision=_page_decision(PageLabelChoice.WEAK))
        service.record_page_label(db, url_id=11, expected_capture_id=124, features=_page_features(),
                                  decision=_page_decision(PageLabelChoice.WEAK, source=PageLabelSource.LLM))
        assert service.review_queue(db)["items"] == [{"url_id": 11, "url": "https://example.com/topic-11"}]
        assert service._review_page(db, limit=1, after=None, unlabeled_only=True) == ([], None)


def test_new_capture_label_replaces_the_discovery_annotation_and_score(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    with postgres_session_factory() as db:
        service.record_page_label(
            db, url_id=10, expected_capture_id=123, features=_page_features(),
            decision=_page_decision(PageLabelChoice.WEAK, discovery=PageDiscoveryLabel.USEFUL),
        )
        assert db.get(GetUrlState, 10).score == 40

        db.add(GetCapture(id=124, url_id=10, artifact_id=1, content_type_code=1, http_status=200))
        db.commit()
        service.record_page_label(
            db, url_id=10, expected_capture_id=124, features=_page_features(),
            decision=_page_decision(PageLabelChoice.IRRELEVANT),
        )

    with postgres_session_factory() as db:
        state = db.get(GetUrlState, 10)
        assert (state.score, state.score_version) == (0, 2)
        row = db.query(TopicPageLabelRecord).one()
        assert row.capture_id == 124
        assert row.discovery is PageDiscoveryLabel.UNKNOWN


def test_online_feedback_follows_commit_for_each_persisted_label(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    calls = []

    def consume(features, label, arm, **_kwargs):
        # A separate transaction observes the label: the callback follows COMMIT.
        with postgres_session_factory() as observer:
            assert observer.query(TopicPageLabelRecord).filter_by(url_id=10).one().label.value == label
        calls.append(label)

    service.bind_online_label(consume)
    with postgres_session_factory() as db:
        service.record_page_label(db, url_id=10, expected_capture_id=123,
            decision=_page_decision(PageLabelChoice.STRONG), features=_page_features())
        service.record_page_label(db, url_id=10, expected_capture_id=123,
            decision=_page_decision(PageLabelChoice.ABSTAIN), features=_page_features())
        db.add(GetCapture(id=124, url_id=10, artifact_id=1, content_type_code=1, http_status=200))
        db.commit()
        service.record_page_label(db, url_id=10, expected_capture_id=124,
            decision=_page_decision(PageLabelChoice.WEAK), features=_page_features())
    # An abstention persists no training target.
    assert calls == ["strong", "weak"]


def test_term_observations_use_only_each_captures_first_persisted_result(postgres_session_factory) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    features = _page_features()
    observed = []
    service.bind_term_label(lambda readable, label, **_kwargs: observed.append((readable, label)))

    with postgres_session_factory() as db:
        service.record_page_label(
            db, url_id=10, expected_capture_id=123, features=features,
            decision=_page_decision(PageLabelChoice.STRONG, source=PageLabelSource.LLM),
        )
        assert observed == [(features.readable_text, "strong")]
        for label in (PageLabelChoice.WEAK, PageLabelChoice.ABSTAIN, PageLabelChoice.STRONG):
            service.record_page_label(
                db, url_id=10, expected_capture_id=123, features=features,
                decision=_page_decision(label, discovery=PageDiscoveryLabel.USEFUL),
            )
        assert len(observed) == 1

        # A later capture is a new term-evidence opportunity.
        db.add(GetCapture(id=124, url_id=10, artifact_id=1, content_type_code=1, http_status=200))
        db.commit()
        service.record_page_label(
            db, url_id=10, expected_capture_id=124, features=features,
            decision=_page_decision(PageLabelChoice.WEAK),
        )
        assert observed == [(features.readable_text, "strong"), (features.readable_text, "weak")]
        assert db.get(GetUrlState, 10).learning_capture_id == 123

        # No per-capture ledger: an initially abstained discovery result closes this opportunity.
        db.add(GetCapture(id=125, url_id=10, artifact_id=1, content_type_code=1, http_status=200))
        db.commit()
        for label in (PageLabelChoice.ABSTAIN, PageLabelChoice.STRONG):
            service.record_page_label(
                db, url_id=10, expected_capture_id=125, features=features,
                decision=_page_decision(label, discovery=PageDiscoveryLabel.USEFUL),
            )
        assert len(observed) == 2

    _add_review_subject(postgres_session_factory, url_id=11, capture_id=126)
    with postgres_session_factory() as db:
        service.record_page_label(
            db, url_id=11, expected_capture_id=126, features=features,
            decision=_page_decision(PageLabelChoice.IRRELEVANT),
        )
    assert observed[-1] == (features.readable_text, "irrelevant")
    assert len(observed) == 3  # Identical text at another URL is a distinct observation.


def test_concurrent_same_capture_labels_emit_one_postcommit_term_observation(postgres_session_factory) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService(storage=MagicMock())
    barrier = Barrier(2)
    observed = []

    def term_label(readable, label, **_kwargs):
        with postgres_session_factory() as observer:
            assert observer.get(TopicPageLabelRecord, 10).capture_id == 123
        observed.append((readable, label))

    service.bind_term_label(term_label)
    features = _page_features()

    def label():
        with postgres_session_factory() as db:
            barrier.wait(timeout=5)
            service.record_page_label(
                db, url_id=10, expected_capture_id=123, features=features,
                decision=_page_decision(PageLabelChoice.STRONG, source=PageLabelSource.LLM),
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: label(), range(2)))
    assert observed == [(features.readable_text, "strong")]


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
        assert (state.score, state.score_version) == (70, SIGNED_INT32_MAX)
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
        assert (state.score, state.score_version) == (70, SIGNED_INT32_MAX)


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


def _add_review_subject(postgres_session_factory, *, url_id: int, capture_id: int) -> None:
    path = f"/topic-{url_id}"
    with postgres_session_factory.begin() as db:
        db.add(GetUrl(id=url_id, full_domain_id=1, is_https=True, path=path, path_digest=path_digest(path)))
        db.flush()
        db.add_all([
            GetUrlState(url_id=url_id, score=70, score_version=0, learning_capture_id=capture_id),
            GetCapture(id=capture_id, url_id=url_id, artifact_id=1, content_type_code=1, http_status=200),
        ])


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
        provenance=ProviderProvenance(
            source=source,
            provider="operator-ui" if source is PageLabelSource.HUMAN else "openai",
            model=None if source is PageLabelSource.HUMAN else "gpt-test",
            prompt_version="page-label-rubric-v1",
        ),
    )
