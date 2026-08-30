from __future__ import annotations

import pytest

from site_package_sdk import UrlScoreConflict, UrlStateAccessError

from aichiver.application.learning.label_authority import (
    PageLabelSource,
    page_label_source_code,
)
from aichiver.application.learning.providers import (
    PageLabelChoice,
    PageLabelDecision,
    ProviderEvidence,
    ProviderProvenance,
)
from aichiver.application.learning.review import TopicReviewService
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
from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.learning.topic.features import (
    PageFeatureExtraction,
    decode_page_feature_vector,
    extract_page_features,
)
from aichiver.site_ai.runtime.context.urls import DirectUrls
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    UNAVAILABLE_FAST_FEEDBACK_LEASES,
    UNAVAILABLE_LEARNING,
)
from aichiver.url_identity import path_digest


def test_human_label_version_fences_a_stale_package_score_writer(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    features = _page_features()

    class Packages:
        @staticmethod
        def route_for_url(**_kwargs):
            raise AssertionError("score updates must not route package code")

    with (
        postgres_session_factory() as package_db,
        postgres_session_factory() as review_db,
    ):
        urls = DirectUrls(
            package_db,
            packages=Packages(),
            target_context_factory=lambda _identity: object(),
            learning=UNAVAILABLE_LEARNING,
            feedback_leases=UNAVAILABLE_FAST_FEEDBACK_LEASES,
        )
        stale = urls.get_states((10,))[0]
        assert stale.score_version == 0

        label = TopicReviewService().record_page_label(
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
        assert persisted.source_code == page_label_source_code(PageLabelSource.HUMAN)
        assert (
            decode_page_feature_vector(bytes(persisted.feature_blob))
            == features.vector
        )


def test_later_llm_label_is_appended_but_cannot_override_human_authority(
    postgres_session_factory,
) -> None:
    _seed_review_subject(postgres_session_factory)
    service = TopicReviewService()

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
    service = TopicReviewService()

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
        examples = tuple(
            service.iter_page_model_rebuild_examples(db, batch_size=1)
        )

    assert first_human is not None
    assert corrected_human is not None
    assert len(examples) == 1
    assert examples[0].label_id == corrected_human.id
    assert examples[0].source is PageLabelSource.HUMAN
    assert examples[0].target == 0.4


def test_label_and_projection_roll_back_together_when_score_fence_is_exhausted(
    postgres_session_factory,
) -> None:
    _seed_review_subject(
        postgres_session_factory,
        score_version=SIGNED_INT32_MAX,
    )

    with postgres_session_factory() as review_db:
        with pytest.raises(RuntimeError, match="exhausted score_version"):
            TopicReviewService().record_page_label(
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


def test_cli_score_reset_fails_atomically_at_version_limit(
    postgres_session_factory,
) -> None:
    _seed_review_subject(
        postgres_session_factory,
        score_version=SIGNED_INT32_MAX,
    )

    from aichiver.cli.workflow_commands import _reset_url_states

    with postgres_session_factory() as db:
        with pytest.raises(UrlStateAccessError, match="made no changes"):
            _reset_url_states(db)
        db.rollback()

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
