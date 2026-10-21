from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

import sqlalchemy as sa

from sqlalchemy.orm import Session

from tests.helpers.learning_features import link_features

from site_package_sdk import (
    FeatureVector,
    HtmlLinkReference,
    LearningDecisionPolicy,
    LearningLineageSnapshot,
    LearningPrediction,
    UrlCandidate,
    UrlScoreConflict,
    UrlStateAccessError,
)
from aichiver.crawl.learning.page_rewards import resolve_authoritative_page_rewards

from aichiver.db.enums import TopicPageLabel
from aichiver.db.models import ApexDomain, GetUrlState, SiteAiPackage

from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.page_reward import PageRewardObservation, PageRewardSource
from aichiver.packages.context import urls as url_module
from aichiver.packages.context.urls import (
    DirectUrls,
    _selected_feedback,
)
from aichiver.crawl.learning.discovery_feedback import (
    MAX_DISCOVERY_ELIGIBLE_CHILDREN,
    MAX_DISCOVERY_FEEDBACK_SUMMARIES,
    DiscoverySummaryKind,
)
from aichiver.packages.context.parent import OperationLearning
from aichiver.packages.contracts import PackageUnavailable

from aichiver.db.url_persistence import find_get_url_by_identity, get_or_create_url

from aichiver.url_identity import canonical_wire_url

pytestmark = pytest.mark.integration


class _Registry:
    def __init__(self, decision) -> None:
        self._decision = decision
        self.calls: list[tuple[int, str]] = []

    def can_admit_many(self, *, package_id: int, urls: list[str]) -> list[object]:
        decisions = []
        for url in urls:
            canonical = canonical_wire_url(url)
            self.calls.append((package_id, canonical))
            decisions.append(self._decision(canonical))
        return decisions


class _PageRewardResolver:
    def __init__(self, db: Session) -> None:
        self._db = db

    def resolve_authoritative_page_rewards(self, url_ids: tuple[int, ...]):
        return resolve_authoritative_page_rewards(self._db, url_ids)


class _UnavailableLearning:
    def predict_page(self, features: FeatureVector) -> LearningPrediction:
        del features
        return LearningPrediction.unavailable()

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
    ) -> list[tuple[LearningPrediction, ...]]:
        return [
            (LearningPrediction.unavailable(), LearningPrediction.unavailable(), LearningPrediction.unavailable())
            for _feature in tuple(features)
        ]

    def status_lineage(self) -> LearningLineageSnapshot:
        return LearningLineageSnapshot()


_NO_LEARNING = _UnavailableLearning()


def _direct_urls(
    db: Session,
    *,
    decision=lambda _url: True,
    learning: object = _NO_LEARNING,
    current_url_id: int | None = None,
    rng: object | None = None,
) -> tuple[DirectUrls, _Registry]:
    registry = _Registry(decision)
    return (
        DirectUrls(
            db,
            packages=registry,
            learning=learning,
            current_url_id=current_url_id,
            page_reward_resolver=_PageRewardResolver(db).resolve_authoritative_page_rewards,
            rng=rng,
        ),
        registry,
    )


def _seed_default_package(db: Session, *other_ids: int) -> None:
    db.add_all(
        SiteAiPackage(
            id=package_id,
            current_commit_oid=None if package_id == 0 else "c" * 40,
        )
        for package_id in (0, *other_ids)
    )
    db.flush()


def _seed_page_label(
    db: Session,
    *,
    url_id: int,
    label: TopicPageLabel,
    source: str,
    created_at: int,
    sample_weight: float = 1.0,
) -> None:
    source_code = 2 if source == "human" else 1
    db.execute(
        sa.text(
            "INSERT INTO topic_page_labels "
            "(url_id, label, confidence, source, provider, "
            "model, prompt_version, reason_codes_json, created_at) "
            "VALUES (:url_id, :label, :confidence, :source_code, "
            ":provider, :model, :prompt_version, "
            "CAST(:reason_codes_json AS jsonb), :created_at) "
            "ON CONFLICT (url_id) DO UPDATE SET "
            "label = excluded.label, confidence = excluded.confidence, "
            "source = excluded.source, provider = excluded.provider, "
            "model = excluded.model, prompt_version = excluded.prompt_version, "
            "reason_codes_json = excluded.reason_codes_json, "
            "created_at = excluded.created_at"
        ),
        {
            "url_id": url_id,
            "label": label.code,
            "source_code": source_code,
            "created_at": created_at,
            "confidence": 1.0 if source_code == 2 else sample_weight,
            "provider": "test",
            "model": None if source_code == 2 else "test-model",
            "prompt_version": "test-v1",
            "reason_codes_json": '["test"]',
        },
    )


def _policy(
    mode: str,
    *,
    uniform: float = 0.0,
    top_k: int = 8,
) -> LearningDecisionPolicy:
    return LearningDecisionPolicy(
        mode=mode,  # type: ignore[arg-type]
        aggregate_top_k=top_k,
        aggregate_power=4.0,
        admission_threshold=0.6,
        admission_floor=0.2,
        cold_exploration=0.9,
        mature_exploration=0.02,
        fast_feedback_probability=0.5,
        uniform_exploration_probability=uniform,
    )


def _prediction(
    value: float,
    *,
    trust: float = 1.0,
    lineage: str = "direct-v1",
) -> LearningPrediction:
    return LearningPrediction(
        expected_value=value,
        model_confidence=0.7,
        trust=trust,
        model_lineage=lineage,
        feature_schema_version=1,
        calibration_contract="calibration-v1",
        served_update_counter=7,
        class_probabilities=(value, 0.0, 1.0 - value),
        base_class_probabilities=(value, 0.0, 1.0 - value),
    )


class _Learning:
    def __init__(
        self,
        values: list[tuple[LearningPrediction, ...]],
        *,
        policy: LearningDecisionPolicy,
    ) -> None:
        self._values = [value if len(value) == 3 else (*value, LearningPrediction.unavailable()) for value in values]
        self.policy = policy
        self.batches: list[tuple[FeatureVector, ...]] = []
        self.status_calls = 0

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
    ) -> list[tuple[LearningPrediction, ...]]:
        features = tuple(features)
        self.batches.append(features)
        offset = sum(len(batch) for batch in self.batches[:-1])
        return self._values[offset : offset + len(features)]

    def predict_page(self, features: FeatureVector) -> LearningPrediction:
        del features
        return LearningPrediction.unavailable()

    def status_lineage(self) -> object:
        self.status_calls += 1
        return LearningLineageSnapshot(
            decision_policy=self.policy,
        )


class _Rng:
    def __init__(
        self,
        draws: list[float],
        ranges: list[int] | None = None,
    ) -> None:
        self._draws = iter(draws)
        self._ranges = iter(() if ranges is None else ranges)

    def random(self) -> float:
        return next(self._draws)

    def randrange(self, stop: int) -> int:
        if stop == 1:
            return 0
        value = next(self._ranges)
        assert 0 <= value < stop
        return value


def test_submit_many_uses_target_admission_and_first_canonical_item(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db, 7)
    custom_apex = ApexDomain(
        apex_hostname="example.com",
        site_ai_package_id=7,
    )
    db.add(custom_apex)
    db.flush()

    existing = get_or_create_url(db, "https://www.example.com/existing")
    existing_state = db.get(GetUrlState, int(existing.id))
    assert existing_state is not None
    existing_state.score = 41
    existing_state.topic_score = 42
    existing_state.one_hop_score = 44
    existing_state.uncertainty = 43
    existing_state.score_version = 9
    denied_existing = get_or_create_url(db, "https://www.example.com/denied")
    db.flush()

    urls, registry = _direct_urls(
        db,
        decision=lambda url: (
            "reject.invalid" not in url and not url.endswith("/denied")
        ),
    )
    results = urls.submit_many(
        [
            UrlCandidate(
                "HTTPS://WWW.EXAMPLE.COM:443/new#source",
                score=11,
                topic_score=12,
                one_hop_score=0,
                uncertainty=13,
            ),
            UrlCandidate(
                "https://www.example.com/new",
                score=101,
                topic_score=102,
                one_hop_score=104,
                uncertainty=103,
            ),
            UrlCandidate(
                "https://www.example.com/existing",
                score=1,
                topic_score=2,
                one_hop_score=4,
                uncertainty=3,
            ),
            UrlCandidate("https://www.example.com/denied"),
            UrlCandidate(
                "https://fresh.invalid/new",
                score=21,
                topic_score=22,
                uncertainty=23,
            ),
            UrlCandidate("https://fresh.invalid/new#again"),
            UrlCandidate("https://reject.invalid/no"),
            UrlCandidate("https://reject.invalid/no#again"),
        ]
    )

    assert [result.outcome for result in results] == [
        "inserted",
        "duplicate",
        "existing",
        "rejected",
        "inserted",
        "duplicate",
        "rejected",
        "duplicate",
    ]
    assert results[1].duplicate_of == 0
    assert results[1].url_id == results[0].url_id
    assert results[5].duplicate_of == 4
    assert results[5].url_id == results[4].url_id
    assert results[7].duplicate_of == 6
    assert results[6].url_id is None
    assert results[7].url_id is None

    inserted = find_get_url_by_identity(db, "https://www.example.com/new")
    assert inserted is not None
    inserted_state = db.get(GetUrlState, int(inserted.id))
    assert inserted_state is not None
    assert (
        inserted_state.score,
        inserted_state.topic_score,
        inserted_state.one_hop_score,
        inserted_state.uncertainty,
        inserted_state.score_version,
    ) == (11, 12, 0, 13, 0)
    assert (
        existing_state.score,
        existing_state.topic_score,
        existing_state.one_hop_score,
        existing_state.uncertainty,
        existing_state.score_version,
    ) == (41, 42, 44, 43, 9)
    assert (
        find_get_url_by_identity(db, "https://www.example.com/denied")
        is denied_existing
    )
    denied_state = db.get(GetUrlState, int(denied_existing.id))
    assert denied_state is not None
    assert denied_state.suppression_reason is None

    assert (
        db.scalar(
            sa.select(ApexDomain).where(ApexDomain.apex_hostname == "fresh.invalid")
        )
        is not None
    )
    assert (
        db.scalar(
            sa.select(ApexDomain).where(ApexDomain.apex_hostname == "reject.invalid")
        )
        is None
    )
    # Each target package decides its own URLs; unknown apexes go to Package 0.
    assert [package_id for package_id, _url in registry.calls] == [7, 7, 7, 0, 0]


@pytest.mark.parametrize(
    ("package_active", "apex_waiting"),
    [(False, False), (True, True)],
)
def test_submit_many_keeps_discovery_when_target_is_waiting_or_modifying(
    direct_adapter_session: Session,
    *,
    package_active: bool,
    apex_waiting: bool,
) -> None:
    db = direct_adapter_session
    db.add_all(
        (
            SiteAiPackage(id=0),
            SiteAiPackage(
                id=7,
                current_commit_oid="c" * 40 if package_active else None,
            ),
        )
    )
    db.flush()
    db.add(
        ApexDomain(
            apex_hostname="updating.example",
            site_ai_package_id=7,
        )
    )
    db.flush()
    from tests.helpers.routing import binding
    from sqlalchemy import select
    if apex_waiting:
        binding(db, db.scalar(select(ApexDomain.id).where(ApexDomain.apex_hostname == "updating.example")))
    urls, registry = _direct_urls(db)

    urls.submit(UrlCandidate("https://updating.example/page"))

    assert registry.calls == ([(7, "https://updating.example/page")] if package_active else [])
    assert find_get_url_by_identity(db, "https://updating.example/page") is not None


def test_blacklisted_link_is_rejected_even_when_target_script_is_waiting(direct_adapter_session):
    from aichiver.db.models import ApexBlacklistEntry
    from aichiver.packages.context.packages import DirectPackages
    db = direct_adapter_session
    _seed_default_package(db)
    db.add(ApexDomain(id=101, apex_hostname='blocked.com'))
    db.flush()
    db.add(ApexBlacklistEntry(apex_domain_id=101))
    db.flush()
    urls, registry = _direct_urls(db)
    result = urls.submit(UrlCandidate('https://sub.blocked.com/page'))
    assert result.outcome == 'rejected'
    assert registry.calls == []
    assert not DirectPackages(db, admission=registry).can_admit_url('https://sub.blocked.com/page')
    assert find_get_url_by_identity(db, 'https://sub.blocked.com/page') is None
    allowed = urls.submit(UrlCandidate('https://allowed.com/page'))
    assert allowed.outcome == 'inserted'


def test_score_cas_and_suppression_share_the_package_transaction(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    current = get_or_create_url(db, "https://example.com/current")
    other = get_or_create_url(db, "https://example.com/other")
    db.flush()

    urls, _registry = _direct_urls(db, current_url_id=int(current.id))
    states = urls.get_states([int(current.id), int(current.id)])
    assert states[0] == states[1]
    assert states[0].one_hop_score is None
    assert states[0].score_version == 0

    updated = urls.update_scores(
        int(current.id),
        expected_score_version=0,
        score=-7,
        topic_score=8,
        one_hop_score=0,
        uncertainty=9,
    )
    assert (
        updated.score,
        updated.topic_score,
        updated.one_hop_score,
        updated.uncertainty,
    ) == (-7, 8, 0, 9)
    assert updated.score_version == 1

    with pytest.raises(UrlScoreConflict) as caught:
        urls.update_scores(
            int(current.id),
            expected_score_version=0,
            score=1,
            topic_score=1,
            one_hop_score=1,
            uncertainty=1,
        )
    assert caught.value.current == updated
    assert caught.value.expected_score_version == 0

    cleared = urls.update_scores(
        int(current.id),
        expected_score_version=1,
        score=10,
        topic_score=11,
        one_hop_score=None,
        uncertainty=12,
    )
    assert cleared.one_hop_score is None
    assert cleared.score_version == 2

    urls.suppress(int(current.id), "runtime-blacklist")
    assert (
        db.scalar(
            sa.select(GetUrlState.suppression_reason).where(
                GetUrlState.url_id == int(current.id)
            )
        )
        == "runtime-blacklist"
    )

    urls.suppress(int(other.id), "other-policy")
    assert (
        db.scalar(
            sa.select(GetUrlState.suppression_reason).where(
                GetUrlState.url_id == int(other.id)
            )
        )
        == "other-policy"
    )
    urls.unsuppress(int(current.id))
    assert (
        db.scalar(
            sa.select(GetUrlState.suppression_reason).where(
                GetUrlState.url_id == int(current.id)
            )
        )
        is None
    )

    with pytest.raises(UrlStateAccessError, match="does not exist"):
        urls.get_states([SIGNED_INT32_MAX])
    with pytest.raises(UrlStateAccessError, match="does not exist"):
        urls.suppress(SIGNED_INT32_MAX, "missing")


def test_complete_discovery_disabled_still_selects_fast_without_predictions(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)

    class DisabledLearning:
        def predict_page(self, features: FeatureVector) -> LearningPrediction:
            raise AssertionError(f"disabled discovery predicted page {features}")

        def predict_links_batch(
            self,
            features: tuple[FeatureVector, ...],
        ) -> list[tuple[LearningPrediction, ...]]:
            raise AssertionError(f"disabled discovery predicted links {features}")

        def status_lineage(self) -> LearningLineageSnapshot:
            return LearningLineageSnapshot(
                decision_policy=_policy("disabled"),
            )

        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"disabled discovery accessed learning.{name}")

    learning = DisabledLearning()
    urls, registry = _direct_urls(
        db,
        decision=lambda url: not url.endswith("/rejected"),
        learning=learning,
        rng=_Rng([0.0, 0.5]),
    )
    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/kept", FeatureVector(link_features(1))),
            HtmlLinkReference(
                "HTTPS://EXAMPLE.COM:443/kept#duplicate",
                FeatureVector(link_features(2)),
            ),
            HtmlLinkReference(
                "https://reject.invalid/rejected",
                FeatureVector(link_features(3)),
            ),
        ),
    )

    assert [item.outcome for item in result.submissions] == [
        "inserted",
        "duplicate",
        "rejected",
    ]
    assert result.submissions[1].duplicate_of == 0
    assert result.selected_index == 0
    assert urls.take_fast_url_ids() == (result.submissions[0].url_id,)
    assert len(registry.calls) == 2
    assert urls.take_selected_feedbacks() == ()
    assert find_get_url_by_identity(db, "https://reject.invalid/rejected") is None


def test_complete_discovery_reports_exact_zero_for_no_static_html_children(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning([], policy=_policy("training"))
    urls, _registry = _direct_urls(db, learning=learning)

    result = urls.submit_discovered_html(())

    assert result.submissions == ()
    assert result.selected_index is None
    summaries = urls.take_discovery_summaries()
    assert len(summaries) == 1
    assert summaries[0].kind is DiscoverySummaryKind.EXACT
    assert summaries[0].eligible_child_count == 0
    assert summaries[0].authoritative_child_values == ()
    assert urls.take_discovery_summaries() == ()


@pytest.mark.parametrize("occurrences", [2, MAX_DISCOVERY_ELIGIBLE_CHILDREN + 1])
def test_duplicate_targets_use_max_for_capture_and_original_sample_for_training(
    direct_adapter_session: Session, occurrences: int,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    first_x = FeatureVector(link_features(1))
    later_x = FeatureVector(link_features(2))
    first_prediction = _prediction(0.1)
    best_prediction = _prediction(0.95)
    learning = _Learning(
        [(first_prediction, LearningPrediction.unavailable())] * (occurrences - 1)
        + [(best_prediction, LearningPrediction.unavailable())],
        policy=_policy("training"),
    )
    urls, _registry = _direct_urls(db, learning=learning, rng=_Rng([0.0, 0.5]))
    result = urls.submit_discovered_html(tuple(
        HtmlLinkReference(
            "https://example.com/shared" if index == 0 else "https://EXAMPLE.com:443/shared#body",
            first_x if index == 0 else later_x,
        ) for index in range(occurrences)
    ))
    assert all(len(batch) <= MAX_DISCOVERY_ELIGIBLE_CHILDREN for batch in learning.batches)
    assert sum(map(len, learning.batches)) == occurrences
    assert result.selected_index == 0
    assert len(result.submissions) == occurrences
    assert all(item.duplicate_of == 0 for item in result.submissions[1:])
    state = db.get(GetUrlState, result.submissions[0].url_id)
    assert state.score == state.topic_score == 95
    (feedback,) = urls.take_selected_feedbacks()
    assert feedback.features == first_x
    assert feedback.direct_prediction == first_prediction
    (summary,) = urls.take_discovery_summaries()
    assert summary.eligible_child_count == 1


def test_complete_discovery_reports_exact_zero_when_target_rejects_every_child(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning([], policy=_policy("training"))
    urls, _registry = _direct_urls(
        db,
        decision=lambda _url: False,
        learning=learning,
    )

    result = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/rejected", FeatureVector(link_features(1))),),
    )

    assert result.submissions[0].outcome == "rejected"
    (summary,) = urls.take_discovery_summaries()
    assert summary.kind is DiscoverySummaryKind.EXACT
    assert summary.eligible_child_count == 0


def test_complete_discovery_distinguishes_fully_and_partially_observed_children(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    first = get_or_create_url(db, "https://example.com/first")
    second = get_or_create_url(db, "https://example.com/second")
    _seed_page_label(
        db,
        url_id=int(first.id),
        label=TopicPageLabel.STRONG,
        source="llm",
        created_at=30,
    )
    _seed_page_label(
        db,
        url_id=int(first.id),
        label=TopicPageLabel.WEAK,
        source="human",
        created_at=40,
    )
    _seed_page_label(
        db,
        url_id=int(second.id),
        label=TopicPageLabel.IRRELEVANT,
        source="human",
        created_at=20,
    )
    predictions = [
        (_prediction(0.9), LearningPrediction.unavailable()),
        (_prediction(0.8), LearningPrediction.unavailable()),
    ]
    learning = _Learning(
        [*predictions, *predictions],
        policy=_policy("training"),
    )
    urls, _registry = _direct_urls(db, learning=learning)

    urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/first", FeatureVector(link_features(1))),
            HtmlLinkReference("https://example.com/second", FeatureVector(link_features(2))),
        ),
    )
    (fully_observed,) = urls.take_discovery_summaries()

    assert fully_observed.kind is DiscoverySummaryKind.EXACT
    assert fully_observed.eligible_child_count == 2
    assert fully_observed.authoritative_child_count == 2
    assert fully_observed.authoritative_child_values == (1.0, 0.0)

    third = get_or_create_url(db, "https://example.com/third")
    urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/first", FeatureVector(link_features(1))),
            HtmlLinkReference("https://example.com/third", FeatureVector(link_features(3))),
        ),
    )
    (partial,) = urls.take_discovery_summaries()

    assert third.id is not None
    assert partial.kind is DiscoverySummaryKind.GROUNDED_LOWER_BOUND
    assert partial.eligible_child_count == 2
    assert partial.authoritative_child_count == 1
    assert partial.authoritative_child_values == (1.0,)


def test_complete_discovery_never_promotes_persisted_scores_to_gold(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    child = get_or_create_url(db, "https://example.com/projected")
    state = db.get(GetUrlState, int(child.id))
    assert state is not None
    state.topic_score = 100
    state.one_hop_score = 100
    state.score = 100
    db.flush()
    learning = _Learning(
        [(_prediction(1.0), _prediction(1.0, lineage="expansion-v1"))],
        policy=_policy("training"),
    )
    urls, _registry = _direct_urls(db, learning=learning)

    urls.submit_discovered_html(
        (
            HtmlLinkReference(
                "https://example.com/projected",
                FeatureVector(link_features(1)),
            ),
        ),
    )
    (summary,) = urls.take_discovery_summaries()

    assert summary.kind is DiscoverySummaryKind.INCOMPLETE
    assert summary.authoritative_child_count == 0
    assert summary.authoritative_child_values == ()


def test_authoritative_page_reward_uses_current_label_regardless_of_source(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    current = get_or_create_url(db, "https://example.com/current")
    _seed_page_label(
        db,
        url_id=int(current.id),
        label=TopicPageLabel.IRRELEVANT,
        source="human",
        created_at=10,
    )
    _seed_page_label(
        db,
        url_id=int(current.id),
        label=TopicPageLabel.WEAK,
        source="human",
        created_at=20,
    )
    _seed_page_label(
        db,
        url_id=int(current.id),
        label=TopicPageLabel.STRONG,
        source="llm",
        created_at=30,
    )
    urls, _registry = _direct_urls(db, current_url_id=int(current.id))

    observation = urls.stage_page_reward_observation(_prediction(0.9))

    assert observation is not None
    assert observation.value == 1.0
    assert observation.source is PageRewardSource.LLM
    assert observation.class_probabilities == (1.0, 0.0, 0.0)
    assert observation.authority_label_id is not None
    assert urls.take_page_reward_observation() == observation
    assert urls.take_page_reward_observation() is None


def test_malformed_authority_resolver_fails_open_for_page_and_discovery(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    current = get_or_create_url(db, "https://example.com/current")
    get_or_create_url(db, "https://example.com/child")
    registry = _Registry(lambda _url: True)

    class MalformedResolver:
        calls = 0

        def resolve_authoritative_page_rewards(
            self,
            url_ids: tuple[int, ...],
        ) -> list[None]:
            self.calls += 1
            return [None for _url_id in url_ids]

    resolver = MalformedResolver()
    learning = _Learning(
        [(_prediction(0.7), LearningPrediction.unavailable())],
        policy=_policy("training"),
    )
    urls = DirectUrls(
        db,
        packages=registry,
        learning=learning,
        current_url_id=int(current.id),
        page_reward_resolver=resolver.resolve_authoritative_page_rewards,
        rng=_Rng([0.0, 0.5]),
    )

    page_observation = urls.stage_page_reward_observation(_prediction(0.6))
    result = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/child", FeatureVector(link_features(1))),),
    )

    assert page_observation is not None
    assert page_observation.source is PageRewardSource.PAGE_MODEL
    assert result.submissions[0].outcome == "existing"
    (summary,) = urls.take_discovery_summaries()
    assert summary.kind is DiscoverySummaryKind.INCOMPLETE
    assert resolver.calls == 2


def test_complete_discovery_summary_capacity_fails_open_without_sidecars(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning([(_prediction(0.5), LearningPrediction.unavailable())], policy=_policy("training"))
    urls, registry = _direct_urls(db, learning=learning, rng=_Rng([0.0, 0.5]))
    for _index in range(MAX_DISCOVERY_FEEDBACK_SUMMARIES):
        urls.submit_discovered_html(())

    overflow = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/ordinary", FeatureVector(link_features(1))),),
    )

    assert overflow.submissions[0].outcome == "inserted"
    assert overflow.selected_index == 0
    assert urls.take_fast_url_ids() == (overflow.submissions[0].url_id,)
    assert len(registry.calls) == 1
    assert len(urls.take_discovery_summaries()) == (MAX_DISCOVERY_FEEDBACK_SUMMARIES)
    assert urls.discovery_summaries_complete is False
    assert urls.take_selected_feedbacks() == ()


def test_training_selector_uses_bulk_pre_submit_history_and_drains_private_data(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    unfetched = get_or_create_url(db, "https://example.com/unfetched")
    fetched = get_or_create_url(db, "https://example.com/fetched")
    unfetched_state = db.get(GetUrlState, int(unfetched.id))
    fetched_state = db.get(GetUrlState, int(fetched.id))
    assert unfetched_state is not None and fetched_state is not None
    # Transport success is not completed package processing.
    unfetched_state.last_fetch_success_at = datetime.now(UTC)
    # Completed processing is durable history even without fetch telemetry.
    fetched_state.processing_completed_count = 1
    assert fetched_state.last_fetch_success_at is None
    db.flush()

    learning = _Learning(
        [
            (_prediction(0.2), _prediction(0.3, lineage="expansion-v1")),
            (_prediction(0.9), _prediction(0.4, lineage="expansion-v1")),
            (_prediction(0.7), LearningPrediction.unavailable()),
        ],
        policy=_policy("training"),
    )
    urls, _registry = _direct_urls(
        db,
        learning=learning,
        rng=_Rng([0.0, 0.5]),
    )
    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/new", FeatureVector(link_features(1))),
            HtmlLinkReference("https://example.com/unfetched", FeatureVector(link_features(2))),
            HtmlLinkReference("https://example.com/fetched", FeatureVector(link_features(3))),
        ),
    )

    assert [item.outcome for item in result.submissions] == [
        "inserted",
        "existing",
        "existing",
    ]
    assert result.selected_index == 1
    assert result.selected is not None
    assert result.selected.url_id == int(unfetched.id)
    assert len(learning.batches) == 1
    assert learning.status_calls == 1
    feedbacks = urls.take_selected_feedbacks()
    assert len(feedbacks) == 1
    feedback = feedbacks[0]
    assert feedback.url_id == int(unfetched.id)
    assert feedback.features == FeatureVector(link_features(2))
    assert feedback.direct_prediction.model_lineage == "direct-v1"
    assert feedback.expansion_prediction.model_lineage == "expansion-v1"
    assert feedback.grounded_child_values == ()
    assert feedback.exact_after_selected is False
    assert feedback.existing_exact_trust is None
    assert urls.take_selected_feedbacks() == ()


def test_failed_discovery_persistence_prevents_partial_feedback(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning(
        [
            (_prediction(0.8), LearningPrediction.unavailable()),
            (_prediction(0.6), LearningPrediction.unavailable()),
        ],
        policy=_policy("training"),
    )
    urls, _registry = _direct_urls(db, learning=learning, rng=_Rng([0.0, 0.5]))
    persist_results = urls._persist_results

    def fail_persistence(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("persistence failed")

    monkeypatch.setattr(urls, "_persist_results", fail_persistence)

    with pytest.raises(RuntimeError, match="persistence failed"):
        urls.submit_discovered_html(
            (HtmlLinkReference("https://example.com/fail", FeatureVector(link_features(1))),),
        )

    assert urls.take_selected_feedbacks() == ()
    assert urls.take_discovery_summaries() == ()
    assert urls.discovery_summaries_complete is False

    # A trusted package may catch the first failure and continue.  Subsequent
    # successful calls still perform ordinary persistence but cannot publish a
    # misleading partial set of operation summaries.
    monkeypatch.setattr(urls, "_persist_results", persist_results)
    urls._rng = _Rng([0.0, 0.5])
    continued = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/continued", FeatureVector(link_features(2))),),
    )
    assert continued.submissions[0].outcome == "inserted"
    assert urls.take_discovery_summaries() == ()


def test_no_fast_choice_keeps_complete_ordinary_discovery(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning(
        [(_prediction(0.8), LearningPrediction.unavailable())],
        policy=_policy("training"),
    )
    urls, _registry = _direct_urls(db, learning=learning, rng=_Rng([0.0, 0.5]))
    monkeypatch.setattr(
        "aichiver.packages.context.urls.select_fast_feedback",
        lambda *_args, **_kwargs: None,
    )

    result = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/no-choice", FeatureVector(link_features(1))),),
    )

    assert result.selected_index is None
    assert urls.take_selected_feedbacks() == ()
    (summary,) = urls.take_discovery_summaries()
    assert summary.kind is DiscoverySummaryKind.INCOMPLETE
    assert urls.discovery_summaries_complete is True


def test_selected_feedback_uses_known_nonselected_children_and_marks_exact(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    selected = get_or_create_url(db, "https://example.com/selected")
    known_high = get_or_create_url(db, "https://example.com/known-high")
    known_low = get_or_create_url(db, "https://example.com/known-low")
    _seed_page_label(
        db,
        url_id=int(known_high.id),
        label=TopicPageLabel.WEAK,
        source="human",
        created_at=10,
        sample_weight=0.6,
    )
    _seed_page_label(
        db,
        url_id=int(known_low.id),
        label=TopicPageLabel.IRRELEVANT,
        source="human",
        created_at=11,
        sample_weight=0.8,
    )
    learning = _Learning(
        [
            (_prediction(0.2), LearningPrediction.unavailable()),
            (_prediction(0.9), LearningPrediction.unavailable()),
            (_prediction(0.7), LearningPrediction.unavailable()),
        ],
        policy=_policy("training"),
    )
    urls, _registry = _direct_urls(
        db,
        learning=learning,
        rng=_Rng([0.0, 0.5], [0]),
    )

    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/selected", FeatureVector(link_features(1))),
            HtmlLinkReference("https://example.com/known-high", FeatureVector(link_features(2))),
            HtmlLinkReference("https://example.com/known-low", FeatureVector(link_features(3))),
        ),
    )

    assert result.selected_index == 0
    (feedback,) = urls.take_selected_feedbacks()
    assert feedback.url_id == int(selected.id)
    assert feedback.grounded_child_values == (1.0, 0.0)
    assert feedback.exact_after_selected is True
    assert feedback.existing_exact_trust == 1.0


def test_unobserved_children_are_not_retained_as_feedback_values(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning(
        [
            (_prediction(0.9), LearningPrediction.unavailable()),
            (_prediction(0.8), LearningPrediction.unavailable()),
            (_prediction(0.7), LearningPrediction.unavailable()),
        ],
        policy=_policy("training", top_k=2),
    )
    urls, _registry = _direct_urls(
        db,
        learning=learning,
        rng=_Rng([0.0, 0.5], [0]),
    )

    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/top", FeatureVector(link_features(1))),
            HtmlLinkReference("https://example.com/second", FeatureVector(link_features(2))),
            HtmlLinkReference("https://example.com/third", FeatureVector(link_features(3))),
        ),
    )

    assert result.selected_index == 0
    (feedback,) = urls.take_selected_feedbacks()
    assert feedback.grounded_child_values == ()
    assert feedback.exact_after_selected is False


@pytest.mark.parametrize("other_prediction", [
    LearningPrediction.unavailable(),
    replace(_prediction(0.8), served_update_counter=8),
    _prediction(0.8, lineage="direct-v2"),
])
def test_selected_feedback_keeps_its_own_prediction_when_other_predictions_change(
    direct_adapter_session: Session, other_prediction: LearningPrediction,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    features = FeatureVector(link_features(1))
    selected_prediction = _prediction(0.2)
    learning = _Learning([
        (selected_prediction, LearningPrediction.unavailable()),
        (other_prediction, LearningPrediction.unavailable()),
    ], policy=_policy("training"))
    urls, _registry = _direct_urls(db, learning=learning, rng=_Rng([0.0, 0.5], [0]))

    result = urls.submit_discovered_html((
        HtmlLinkReference("https://example.com/selected", features),
        HtmlLinkReference("https://example.com/other", FeatureVector(link_features(2))),
    ))

    assert result.selected_index == 0
    (feedback,) = urls.take_selected_feedbacks()
    assert feedback.features == features
    assert feedback.direct_prediction is selected_prediction
    assert feedback.grounded_child_values == ()
    assert feedback.exact_after_selected is False


def test_partial_authority_retains_only_observed_child_values() -> None:
    predictions = (_prediction(0.9), _prediction(0.8), _prediction(0.7))
    feedback = _selected_feedback(
        url_id=1,
        features=FeatureVector(link_features(1)),
        selected_predictions=(predictions[0], LearningPrediction.unavailable(), LearningPrediction.unavailable()),
        selected_index=0,
        authoritative_observations=(
            None,
            PageRewardObservation(
                0.1,
                0.8,
                PageRewardSource.HUMAN,
                authority_label_id=1,
            ),
            None,
        ),
        top_k=2,
    )

    assert feedback.grounded_child_values == (0.1,)
    assert feedback.exact_after_selected is False
    assert feedback.existing_exact_trust is None


def test_exact_snapshot_larger_than_frame_keeps_only_sufficient_top_k() -> None:
    predictions = tuple(_prediction(0.9 - index / 1_000) for index in range(66))
    observations = (
        None,
        *tuple(
            PageRewardObservation(
                index / 65,
                1.0 - index / 1_000,
                PageRewardSource.HUMAN,
                authority_label_id=index,
            )
            for index in range(1, 66)
        ),
    )
    feedback = _selected_feedback(
        url_id=1,
        features=FeatureVector(link_features(1)),
        selected_predictions=(predictions[0], LearningPrediction.unavailable(), LearningPrediction.unavailable()),
        selected_index=0,
        authoritative_observations=observations,
        top_k=64,
    )

    assert feedback.exact_after_selected is True
    assert feedback.grounded_child_values == tuple(
        index / 65 for index in range(65, 1, -1)
    )
    assert feedback.existing_exact_trust == pytest.approx(0.935)


def test_admission_fast_override_persists_low_and_high_in_one_shared_path(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning(
        [
            (_prediction(0.95), LearningPrediction.unavailable()),
            (_prediction(0.01), LearningPrediction.unavailable()),
        ],
        policy=_policy("admission"),
    )
    urls, _registry = _direct_urls(
        db,
        learning=learning,
        rng=_Rng([0.5, 0.0, 0.5], [1]),
    )
    persisted: list[str] = []
    original = url_module.get_or_create_urls

    def spy(session, creations):
        persisted.extend(item.identity.canonical_url for item in creations)
        return original(session, creations)

    monkeypatch.setattr(url_module, "get_or_create_urls", spy)
    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/high", FeatureVector(link_features(1))),
            HtmlLinkReference("https://example.com/low", FeatureVector(link_features(2))),
        ),
    )

    assert [item.outcome for item in result.submissions] == ["inserted", "inserted"]
    assert result.selected_index == 1
    assert sorted(persisted) == [
        "https://example.com/high",
        "https://example.com/low",
    ]
    high = find_get_url_by_identity(db, "https://example.com/high")
    low = find_get_url_by_identity(db, "https://example.com/low")
    assert high is not None and low is not None
    high_state = db.get(GetUrlState, int(high.id))
    low_state = db.get(GetUrlState, int(low.id))
    assert high_state is not None and low_state is not None
    assert (high_state.score, high_state.topic_score) == (95, 95)
    assert (low_state.score, low_state.topic_score) == (1, 1)


def test_learning_exception_uses_cold_recall_without_model_feedback(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)

    class BrokenRuntime:
        def predict_links_batch(self, features: object, *, deadline: object) -> object:
            raise RuntimeError("learning unavailable")

        def status_lineage(self, *, deadline: object) -> object:
            return LearningLineageSnapshot(decision_policy=_policy("active"))

    # The per-call learning adapter is what fails open to cold recall.
    learning = OperationLearning(BrokenRuntime(), None)
    urls, _registry = _direct_urls(
        db,
        learning=learning,
        rng=_Rng([0.1, 0.0, 0.5]),
    )
    result = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/cold", FeatureVector(link_features(1))),),
    )

    assert result.submissions[0].outcome == "inserted"
    assert result.selected_index == 0
    assert urls.take_fast_url_ids() == (result.submissions[0].url_id,)
    assert urls.take_selected_feedbacks() == ()
    row = find_get_url_by_identity(db, "https://example.com/cold")
    assert row is not None
    state = db.get(GetUrlState, int(row.id))
    assert state is not None
    assert (state.score, state.topic_score, state.one_hop_score, state.uncertainty) == (
        0,
        0,
        None,
        100,
    )


def test_discovery_prediction_changes_admission_and_priority_without_changing_e1(direct_adapter_session):
    from dataclasses import replace
    db = direct_adapter_session
    _seed_default_package(db)
    policy = replace(_policy('active'), fast_feedback_probability=0)
    direct = _prediction(0.1)
    expansion = _prediction(0.8, lineage='one-hop')
    learning = _Learning([
        (direct, expansion, _prediction(0, lineage='discovery')),
        (direct, expansion, _prediction(1, lineage='discovery')),
    ], policy=policy)
    urls, _ = _direct_urls(db, learning=learning, rng=_Rng([0.5, 0.5, 0.9]))
    result = urls.submit_discovered_html((
        HtmlLinkReference('https://example.com/unhelpful', FeatureVector(())),
        HtmlLinkReference('https://example.com/directory', FeatureVector(())),
    ))
    assert [row.outcome for row in result.submissions] == ['rejected', 'inserted']
    state = db.get(GetUrlState, result.submissions[1].url_id)
    assert state.score == 55
    assert state.topic_score == 10
    assert state.discovery_score == 100
    assert state.one_hop_score == 80
    assert not urls.take_selected_feedbacks()
