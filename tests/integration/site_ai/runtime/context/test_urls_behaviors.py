from __future__ import annotations

from datetime import UTC, datetime

import pytest

import sqlalchemy as sa

from sqlalchemy.orm import Session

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
from aichiver.application.learning.page_rewards import (
    resolve_authoritative_page_rewards,
)

from aichiver.db.enums import TopicPageLabel
from aichiver.db.models import ApexDomain, GetUrlState, SiteAiPackage

from aichiver.integer_limits import SIGNED_INT32_MAX
from aichiver.page_reward import PageRewardObservation, PageRewardSource
from aichiver.site_ai.runtime.context.urls import (
    DirectUrls,
    TargetApexIdentity,
    _selected_feedback,
)
from aichiver.site_ai.extensions.discovery_feedback import (
    MAX_DISCOVERY_FEEDBACK_SUMMARIES,
    DiscoverySummaryKind,
)
from aichiver.site_ai.extensions.fast_feedback import (
    FastFeedbackChoice,
    FastFeedbackHistory,
    FastFeedbackSelectionBranch,
)
from aichiver.site_ai.runtime.package_registry import (
    PackageContractError,
    PackageSnapshotError,
)

from aichiver.storage.shared import find_get_url_by_identity, get_or_create_url

from aichiver.url_identity import canonical_wire_url

pytestmark = pytest.mark.integration


class _Handler:
    def __init__(self, decision) -> None:
        self._decision = decision

    def can_admit_url(self, url: str):
        return self._decision(url)


class _Registry:
    def __init__(self, decision) -> None:
        self._decision = decision
        self.calls: list[tuple[int, TargetApexIdentity, str]] = []

    def route_for_url(self, *, package_id: int, ctx: object, url: str):
        assert isinstance(ctx, TargetApexIdentity)
        canonical = canonical_wire_url(url)
        self.calls.append((package_id, ctx, canonical))
        return object(), canonical, _Handler(self._decision)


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
    ) -> list[tuple[LearningPrediction, LearningPrediction]]:
        return [
            (LearningPrediction.unavailable(), LearningPrediction.unavailable())
            for _feature in features
        ]

    def status_lineage(self) -> LearningLineageSnapshot:
        return LearningLineageSnapshot()


class _FeedbackLeases:
    def __init__(self, *, reservable: bool = True) -> None:
        self.reservable = reservable
        self.reserve_calls = 0
        self.cancelled_tokens: list[int] = []

    def reserve(self) -> int | None:
        self.reserve_calls += 1
        return self.reserve_calls if self.reservable else None

    def cancel(self, reservation_token: int) -> bool:
        self.cancelled_tokens.append(reservation_token)
        return True


_NO_LEARNING = _UnavailableLearning()
_NO_FEEDBACK_LEASES = _FeedbackLeases(reservable=False)


def _direct_urls(
    db: Session,
    *,
    decision=lambda _url: True,
    learning: object = _NO_LEARNING,
    feedback_leases: object | None = None,
    current_url_id: int | None = None,
    rng: object | None = None,
) -> tuple[DirectUrls, _Registry]:
    registry = _Registry(decision)
    return (
        DirectUrls(
            db,
            packages=registry,
            target_context_factory=lambda identity: identity,
            learning=learning,
            feedback_leases=(
                getattr(learning, "feedback_leases", _NO_FEEDBACK_LEASES)
                if feedback_leases is None
                else feedback_leases
            ),
            current_url_id=current_url_id,
            page_reward_resolver=_PageRewardResolver(db),
            rng=rng,
        ),
        registry,
    )


def _seed_default_package(db: Session, *other_ids: int) -> None:
    db.add_all(
        SiteAiPackage(
            id=package_id,
            is_active=True,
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
            "(url_id, label, feature_blob, confidence, source_code, provider, "
            "model, prompt_version, reason_codes_json, evidence_json, created_at) "
            "VALUES (:url_id, :label, :feature_blob, :confidence, :source_code, "
            ":provider, :model, :prompt_version, "
            "CAST(:reason_codes_json AS jsonb), CAST(:evidence_json AS jsonb), "
            ":created_at)"
        ),
        {
            "url_id": url_id,
            "label": label.code,
            "source_code": source_code,
            "created_at": created_at,
            "confidence": 1.0 if source_code == 2 else sample_weight,
            "feature_blob": b"x" * 18,
            "provider": "test",
            "model": None if source_code == 2 else "test-model",
            "prompt_version": "test-v1",
            "reason_codes_json": '["test"]',
            "evidence_json": "[]",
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
        uniform_exploration_probability=uniform,
        feedback_capacity=256,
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
    )


class _Learning:
    def __init__(
        self,
        values: list[tuple[LearningPrediction, LearningPrediction]],
        *,
        policy: LearningDecisionPolicy,
    ) -> None:
        self._values = values
        self.policy = policy
        self.feedback_leases = _FeedbackLeases()
        self.batches: list[tuple[FeatureVector, ...]] = []
        self.status_calls = 0

    @property
    def reserve_calls(self) -> int:
        return self.feedback_leases.reserve_calls

    @property
    def cancelled_tokens(self) -> list[int]:
        return self.feedback_leases.cancelled_tokens

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
    ) -> list[tuple[LearningPrediction, LearningPrediction]]:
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
    assert [(call[0], call[1].apex_domain_id) for call in registry.calls] == [
        (7, int(custom_apex.id)),
        (7, int(custom_apex.id)),
        (7, int(custom_apex.id)),
        (0, None),
        (0, None),
    ]


def test_submit_many_rejects_non_boolean_admission_without_creating_identity(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    urls, _registry = _direct_urls(db, decision=lambda _url: 1)

    with pytest.raises(PackageContractError, match="exact bool"):
        urls.submit(UrlCandidate("https://not-created.invalid/path"))

    assert db.scalar(sa.select(sa.func.count(ApexDomain.id))) == 0


@pytest.mark.parametrize(
    ("package_active", "apex_waiting"),
    [(False, False), (True, True)],
)
def test_submit_many_blocks_an_unavailable_target_binding(
    direct_adapter_session: Session,
    *,
    package_active: bool,
    apex_waiting: bool,
) -> None:
    db = direct_adapter_session
    db.add_all(
        (
            SiteAiPackage(id=0, is_active=True),
            SiteAiPackage(
                id=7,
                is_active=package_active,
                current_commit_oid="c" * 40 if package_active else None,
            ),
        )
    )
    db.flush()
    db.add(
        ApexDomain(
            apex_hostname="updating.example",
            site_ai_package_id=7,
            site_ai_package_waiting=apex_waiting,
        )
    )
    db.flush()
    urls, registry = _direct_urls(db)

    with pytest.raises(PackageSnapshotError, match="current package is unavailable"):
        urls.submit(UrlCandidate("https://updating.example/page"))

    assert registry.calls == []
    assert find_get_url_by_identity(db, "https://updating.example/page") is None


def test_score_cas_and_suppression_overlay_are_transaction_bound(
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

    with pytest.raises(UrlStateAccessError, match="one_hop_score"):
        urls.update_scores(
            int(other.id),
            expected_score_version=0,
            score=1,
            topic_score=2,
            one_hop_score=True,  # type: ignore[arg-type]
            uncertainty=3,
        )

    db.execute(
        sa.update(GetUrlState)
        .where(GetUrlState.url_id == int(current.id))
        .values(score_version=SIGNED_INT32_MAX)
    )
    with pytest.raises(UrlStateAccessError, match="exhausted"):
        urls.update_scores(
            int(current.id),
            expected_score_version=SIGNED_INT32_MAX,
            score=3,
            topic_score=4,
            one_hop_score=5,
            uncertainty=5,
        )
    assert (
        db.scalar(
            sa.select(GetUrlState.score_version).where(
                GetUrlState.url_id == int(current.id)
            )
        )
        == SIGNED_INT32_MAX
    )

    urls.suppress(int(current.id), "runtime-blacklist")
    assert urls.suppression_change.changed is True
    assert urls.suppression_change.value == "runtime-blacklist"
    assert (
        db.scalar(
            sa.select(GetUrlState.suppression_reason).where(
                GetUrlState.url_id == int(current.id)
            )
        )
        is None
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
    assert urls.suppression_change.changed is True
    assert urls.suppression_change.value is None

    with pytest.raises(UrlStateAccessError, match="does not exist"):
        urls.get_states([SIGNED_INT32_MAX])
    with pytest.raises(UrlStateAccessError, match="PostgreSQL INTEGER"):
        urls.get_states([True])
    with pytest.raises(UrlStateAccessError, match="does not exist"):
        urls.suppress(SIGNED_INT32_MAX, "missing")


def test_complete_discovery_disabled_is_target_only_and_never_calls_learning(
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
        ) -> list[tuple[LearningPrediction, LearningPrediction]]:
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
        feedback_leases=_NO_FEEDBACK_LEASES,
    )
    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/kept", FeatureVector((1,))),
            HtmlLinkReference(
                "HTTPS://EXAMPLE.COM:443/kept#duplicate",
                FeatureVector((2,)),
            ),
            HtmlLinkReference(
                "https://reject.invalid/rejected",
                FeatureVector((3,)),
            ),
        ),
    )

    assert [item.outcome for item in result.submissions] == [
        "inserted",
        "duplicate",
        "rejected",
    ]
    assert result.submissions[1].duplicate_of == 0
    assert result.selected_index is None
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
        (HtmlLinkReference("https://example.com/rejected", FeatureVector((1,))),),
    )

    assert result.submissions[0].outcome == "rejected"
    summary, = urls.take_discovery_summaries()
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
        created_at=10,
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
            HtmlLinkReference("https://example.com/first", FeatureVector((1,))),
            HtmlLinkReference("https://example.com/second", FeatureVector((2,))),
        ),
    )
    fully_observed, = urls.take_discovery_summaries()

    assert fully_observed.kind is DiscoverySummaryKind.EXACT
    assert fully_observed.eligible_child_count == 2
    assert fully_observed.authoritative_child_count == 2
    assert fully_observed.authoritative_child_values == (0.4, 0.0)

    third = get_or_create_url(db, "https://example.com/third")
    urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/first", FeatureVector((1,))),
            HtmlLinkReference("https://example.com/third", FeatureVector((3,))),
        ),
    )
    partial, = urls.take_discovery_summaries()

    assert third.id is not None
    assert partial.kind is DiscoverySummaryKind.GROUNDED_LOWER_BOUND
    assert partial.eligible_child_count == 2
    assert partial.authoritative_child_count == 1
    assert partial.authoritative_child_values == (0.4,)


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
                FeatureVector((1,)),
            ),
        ),
    )
    summary, = urls.take_discovery_summaries()

    assert summary.kind is DiscoverySummaryKind.INCOMPLETE
    assert summary.authoritative_child_count == 0
    assert summary.authoritative_child_values == ()


def test_authoritative_page_reward_prefers_human_then_latest_same_source(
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
    _seed_page_label(
        db,
        url_id=int(current.id),
        label=TopicPageLabel.STRONG,
        source="human",
        created_at=20,
    )
    urls, _registry = _direct_urls(db, current_url_id=int(current.id))

    observation = urls.stage_page_reward_observation(_prediction(0.9))

    assert observation is not None
    assert observation.value == 1.0
    assert observation.source is PageRewardSource.HUMAN
    assert observation.authority_label_id is not None
    assert urls.take_page_reward_observation(public_page_reward=1.0) == observation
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
        target_context_factory=lambda identity: identity,
        learning=learning,
        feedback_leases=learning.feedback_leases,
        current_url_id=int(current.id),
        page_reward_resolver=resolver,
        rng=_Rng([0.5]),
    )

    page_observation = urls.stage_page_reward_observation(_prediction(0.6))
    result = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/child", FeatureVector((1,))),),
    )

    assert page_observation is not None
    assert page_observation.source is PageRewardSource.PAGE_MODEL
    assert result.submissions[0].outcome == "existing"
    summary, = urls.take_discovery_summaries()
    assert summary.kind is DiscoverySummaryKind.INCOMPLETE
    assert resolver.calls == 2


def test_complete_discovery_summary_capacity_fails_open_without_sidecars(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning([], policy=_policy("training"))
    urls, registry = _direct_urls(db, learning=learning)
    for _index in range(MAX_DISCOVERY_FEEDBACK_SUMMARIES):
        urls.submit_discovered_html(())

    overflow = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/ordinary", FeatureVector((1,))),),
    )

    assert overflow.submissions[0].outcome == "inserted"
    assert overflow.selected_index is None
    assert len(registry.calls) == 1
    assert len(urls.take_discovery_summaries()) == (
        MAX_DISCOVERY_FEEDBACK_SUMMARIES
    )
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
        rng=_Rng([0.5]),
    )
    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/new", FeatureVector((1,))),
            HtmlLinkReference("https://example.com/unfetched", FeatureVector((2,))),
            HtmlLinkReference("https://example.com/fetched", FeatureVector((3,))),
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
    assert feedback.submission_index == 1
    assert feedback.history.value == "existing_unfetched"
    assert feedback.features == FeatureVector((2,))
    assert feedback.direct_prediction.model_lineage == "direct-v1"
    assert feedback.expansion_prediction.model_lineage == "expansion-v1"
    assert feedback.frozen_child_values == (0.9, 0.7, 0.2)
    assert feedback.grounded_child_values == ()
    assert feedback.selected_frozen_index == 0
    assert feedback.selected_was_prediction_top1 is True
    assert feedback.exact_after_selected is False
    assert feedback.existing_exact_trust is None
    assert feedback.reservation_token == 1
    assert urls.take_selected_feedbacks() == ()


def test_fast_feedback_status_cannot_override_without_atomic_reservation(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)

    learning = _Learning(
        [(_prediction(0.01), LearningPrediction.unavailable())],
        policy=_policy("admission"),
    )
    learning.feedback_leases.reservable = False
    urls, _registry = _direct_urls(db, learning=learning, rng=_Rng([0.5]))

    result = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/low", FeatureVector((1,))),),
    )

    assert result.submissions[0].outcome == "rejected"
    assert result.selected_index is None
    assert learning.reserve_calls == 1
    assert learning.cancelled_tokens == []
    assert urls.take_selected_feedbacks() == ()


def test_atomic_reservation_is_the_only_fast_feedback_capacity_fact(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning(
        [(_prediction(0.8), LearningPrediction.unavailable())],
        policy=_policy("training"),
    )
    urls, _registry = _direct_urls(db, learning=learning, rng=_Rng([0.5]))

    result = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/reserved", FeatureVector((1,))),),
    )

    assert result.selected_index == 0
    feedback, = urls.take_selected_feedbacks()
    assert feedback.reservation_token == 1
    assert learning.reserve_calls == 1
    assert learning.cancelled_tokens == []


def test_fast_feedback_reservation_is_cancelled_when_persistence_fails(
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
    urls, _registry = _direct_urls(db, learning=learning, rng=_Rng([0.5]))
    persist_results = urls._persist_results

    def fail_persistence(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("persistence failed")

    monkeypatch.setattr(urls, "_persist_results", fail_persistence)

    with pytest.raises(RuntimeError, match="persistence failed"):
        urls.submit_discovered_html(
            (HtmlLinkReference("https://example.com/fail", FeatureVector((1,))),),
        )

    assert learning.reserve_calls == 1
    assert learning.cancelled_tokens == [1]
    assert urls.take_selected_feedbacks() == ()
    assert urls.take_discovery_summaries() == ()
    assert urls.discovery_summaries_complete is False

    # A trusted package may catch the first failure and continue.  Subsequent
    # successful calls still perform ordinary persistence but cannot publish a
    # misleading partial set of operation summaries.
    monkeypatch.setattr(urls, "_persist_results", persist_results)
    continued = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/continued", FeatureVector((2,))),),
    )
    assert continued.submissions[0].outcome == "inserted"
    assert urls.take_discovery_summaries() == ()


def test_fast_feedback_reservation_is_cancelled_when_selector_has_no_choice(
    direct_adapter_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    learning = _Learning(
        [(_prediction(0.8), LearningPrediction.unavailable())],
        policy=_policy("training"),
    )
    urls, _registry = _direct_urls(db, learning=learning, rng=_Rng([0.5]))
    monkeypatch.setattr(
        "aichiver.site_ai.runtime.context.urls.select_fast_feedback",
        lambda *_args, **_kwargs: None,
    )

    result = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/no-choice", FeatureVector((1,))),),
    )

    assert result.selected_index is None
    assert learning.reserve_calls == 1
    assert learning.cancelled_tokens == [1]
    assert urls.take_selected_feedbacks() == ()
    summary, = urls.take_discovery_summaries()
    assert summary.kind is DiscoverySummaryKind.INCOMPLETE
    assert urls.discovery_summaries_complete is True


def test_selected_feedback_replaces_known_nonselected_children_and_marks_exact(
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
        rng=_Rng([0.5], [1, 1]),
    )

    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/selected", FeatureVector((1,))),
            HtmlLinkReference("https://example.com/known-high", FeatureVector((2,))),
            HtmlLinkReference("https://example.com/known-low", FeatureVector((3,))),
        ),
    )

    assert result.selected_index == 0
    feedback, = urls.take_selected_feedbacks()
    assert feedback.url_id == int(selected.id)
    assert feedback.frozen_child_values == (0.2, 0.4, 0.0)
    assert feedback.grounded_child_values == (0.4, 0.0)
    assert feedback.selected_frozen_index == 0
    assert feedback.selected_was_prediction_top1 is False
    assert feedback.top_dominance == pytest.approx(
        0.2**4 / (0.9**4 + 0.7**4 + 0.2**4)
    )
    assert feedback.exact_after_selected is True
    assert feedback.existing_exact_trust == 1.0
    assert feedback.reservation_token == 1


def test_top1_correction_snapshot_retains_the_rank_k_plus_one_replacement(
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
        rng=_Rng([0.5], [1, 1]),
    )

    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/top", FeatureVector((1,))),
            HtmlLinkReference("https://example.com/second", FeatureVector((2,))),
            HtmlLinkReference("https://example.com/third", FeatureVector((3,))),
        ),
    )

    assert result.selected_index == 0
    feedback, = urls.take_selected_feedbacks()
    assert feedback.frozen_child_values == (0.9, 0.8, 0.7)
    corrected = list(feedback.frozen_child_values)
    corrected[feedback.selected_frozen_index] = 0.0
    assert sorted(corrected, reverse=True)[:2] == [0.8, 0.7]
    assert feedback.selected_was_prediction_top1 is True
    assert feedback.exact_after_selected is False


def test_partial_authority_never_contaminates_the_weak_prediction_snapshot() -> None:
    predictions = (_prediction(0.9), _prediction(0.8), _prediction(0.7))
    feedback = _selected_feedback(
        url_id=1,
        submission_index=0,
        choice=FastFeedbackChoice(
            0,
            FastFeedbackHistory.NEW,
            FastFeedbackSelectionBranch.HISTORY,
        ),
        features=FeatureVector((1,)),
        selected_predictions=(predictions[0], LearningPrediction.unavailable()),
        canonical_targets=(
            "https://example.com/top",
            "https://example.com/second",
            "https://example.com/third",
        ),
        predictions=predictions,
        selected_prediction_index=0,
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
        power=4.0,
        reservation_token=1,
    )

    assert feedback.frozen_child_values == (0.9, 0.8, 0.7)
    assert feedback.grounded_child_values == (0.1,)
    assert feedback.exact_after_selected is False
    assert feedback.existing_exact_trust is None
    corrected = list(feedback.frozen_child_values)
    corrected[feedback.selected_frozen_index] = 0.0
    assert sorted(corrected, reverse=True)[:2] == [0.8, 0.7]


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
        submission_index=0,
        choice=FastFeedbackChoice(
            0,
            FastFeedbackHistory.NEW,
            FastFeedbackSelectionBranch.HISTORY,
        ),
        features=FeatureVector((1,)),
        selected_predictions=(predictions[0], LearningPrediction.unavailable()),
        canonical_targets=tuple(
            f"https://example.com/{index:03d}" for index in range(66)
        ),
        predictions=predictions,
        selected_prediction_index=0,
        authoritative_observations=observations,
        top_k=64,
        power=4.0,
        reservation_token=1,
    )

    assert feedback.exact_after_selected is True
    assert len(feedback.frozen_child_values) == 65
    assert feedback.frozen_child_values[0] == 0.9
    assert feedback.grounded_child_values == tuple(
        index / 65 for index in range(65, 1, -1)
    )
    assert feedback.existing_exact_trust == pytest.approx(0.935)


def test_prediction_top1_ties_use_canonical_snapshot_order(
    direct_adapter_session: Session,
) -> None:
    db = direct_adapter_session
    _seed_default_package(db)
    first_learning = _Learning(
        [
            (_prediction(0.9), LearningPrediction.unavailable()),
            (_prediction(0.9), LearningPrediction.unavailable()),
        ],
        policy=_policy("training", top_k=1),
    )
    first_urls, _registry = _direct_urls(
        db,
        learning=first_learning,
        rng=_Rng([0.5], [0]),
    )

    first_result = first_urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/tie-z-1", FeatureVector((1,))),
            HtmlLinkReference("https://example.com/tie-a-1", FeatureVector((2,))),
        ),
    )

    assert first_result.selected_index == 1
    canonical_feedback, = first_urls.take_selected_feedbacks()
    assert canonical_feedback.frozen_child_values == (0.9, 0.9)
    assert canonical_feedback.selected_was_prediction_top1 is True

    second_learning = _Learning(
        [
            (_prediction(0.9), LearningPrediction.unavailable()),
            (_prediction(0.9), LearningPrediction.unavailable()),
        ],
        policy=_policy("training", top_k=1),
    )
    second_urls, _registry = _direct_urls(
        db,
        learning=second_learning,
        rng=_Rng([0.5], [1]),
    )
    second_result = second_urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/tie-a-1", FeatureVector((2,))),
            HtmlLinkReference("https://example.com/tie-z-1", FeatureVector((1,))),
        ),
    )

    assert second_result.selected_index == 0
    reordered_feedback, = second_urls.take_selected_feedbacks()
    assert reordered_feedback.selected_was_prediction_top1 is True

    third_learning = _Learning(
        [
            (_prediction(0.9), LearningPrediction.unavailable()),
            (_prediction(0.9), LearningPrediction.unavailable()),
        ],
        policy=_policy("training", top_k=1),
    )
    third_urls, _registry = _direct_urls(
        db,
        learning=third_learning,
        rng=_Rng([0.5], [0]),
    )
    third_result = third_urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/tie-a-1", FeatureVector((2,))),
            HtmlLinkReference("https://example.com/tie-z-1", FeatureVector((1,))),
        ),
    )

    assert third_result.selected_index == 1
    noncanonical_feedback, = third_urls.take_selected_feedbacks()
    assert noncanonical_feedback.selected_was_prediction_top1 is False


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
        rng=_Rng([0.5, 0.5], [0]),
    )
    persisted: list[str] = []
    original = urls._persist

    def spy(item):
        persisted.append(item.canonical_url)
        return original(item)

    monkeypatch.setattr(urls, "_persist", spy)
    result = urls.submit_discovered_html(
        (
            HtmlLinkReference("https://example.com/high", FeatureVector((1,))),
            HtmlLinkReference("https://example.com/low", FeatureVector((2,))),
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

    class BrokenLearning:
        def predict_page(self, features: FeatureVector) -> LearningPrediction:
            del features
            return LearningPrediction.unavailable()

        def predict_links_batch(self, features: object) -> object:
            del features
            raise RuntimeError("learning unavailable")

        def status_lineage(self) -> object:
            return LearningLineageSnapshot(
                decision_policy=_policy("active"),
            )

    learning = BrokenLearning()
    urls, _registry = _direct_urls(
        db,
        learning=learning,
        rng=_Rng([0.1]),
    )
    result = urls.submit_discovered_html(
        (HtmlLinkReference("https://example.com/cold", FeatureVector((1,))),),
    )

    assert result.submissions[0].outcome == "inserted"
    assert result.selected_index is None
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
