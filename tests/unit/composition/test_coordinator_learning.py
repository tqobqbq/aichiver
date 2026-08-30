from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event, Lock, Thread
import math
import time

import pytest
from site_package_sdk import FeatureVector, LearningPrediction, ProcessUrlResult

import aichiver.composition.coordinator_learning as coordinator_module
from aichiver.composition.coordinator_learning import (
    MAX_SERVED_UPDATE_STALENESS,
    CoordinatorLearningRuntime,
    PageDirectRebuildSample,
    build_coordinator_learning_runtime,
)
from aichiver.application.learning.page_predictor import (
    DurablePageModelPredictor,
)
from aichiver.learning.discovery.policy import (
    LearningMode,
    PolicyError,
    load_topic_learning_policy,
)
from aichiver.learning.model.checkpoint import (
    FamilyCheckpointStore,
    FamilyCheckpointUnavailable,
)
from aichiver.learning.model.families import (
    ModelFamilies,
    ModelFamily,
    ModelFamilyName,
    create_model_family,
)
from aichiver.site_ai.extensions.discovery_feedback import (
    DiscoveryFeedbackSummary,
)
from aichiver.site_ai.extensions.fast_feedback import (
    DirectUpdateDecision,
    FastFeedbackReleaseReason,
    FastFeedbackTicket,
    FastFeedbackHistory,
    FastFeedbackSelectionBranch,
    FastFeedbackSettlement,
    LanePushResult,
    OneHopParentFrame,
    OneHopSettlementDecision,
    OneHopSettlementKind,
)
from aichiver.page_reward import (
    PageRewardObservation,
    PageRewardSource,
)
from aichiver.site_ai.runtime.context.urls import SelectedDiscoveryFeedback
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    LEARNING_RPC_BATCH_MAX_ITEMS,
)


def _runtime(
    tmp_path: Path,
    mode: LearningMode,
    *,
    checkpoint_every_updates: int = 10_000,
    families: ModelFamilies | None = None,
) -> CoordinatorLearningRuntime:
    policy = replace(load_topic_learning_policy(), mode=mode)
    if mode is LearningMode.DISABLED:
        return CoordinatorLearningRuntime(
            policy=policy,
            checkpoint_store=None,
            families=None,
            checkpoint_every_updates=checkpoint_every_updates,
        )
    return CoordinatorLearningRuntime(
        policy=policy,
        checkpoint_store=FamilyCheckpointStore(
            tmp_path / f"{mode.value}.waft"
        ),
        families=ModelFamilies.fresh() if families is None else families,
        checkpoint_every_updates=checkpoint_every_updates,
    )


def _direct_decision(
    prediction: LearningPrediction,
    *,
    features: tuple[int, ...] = (1, 3),
    reward: float = 0.75,
    sample_weight: float = 1.0,
) -> DirectUpdateDecision:
    return DirectUpdateDecision(
        features=features,
        target_value=reward,
        sample_weight=sample_weight,
        served_prediction=prediction,
    )


def _reserved_discovery(
    runtime: CoordinatorLearningRuntime,
    *,
    url_id: int,
    features: FeatureVector,
    direct_prediction: LearningPrediction | None = None,
    expansion_prediction: LearningPrediction | None = None,
) -> SelectedDiscoveryFeedback:
    owner = object()
    token = runtime.reserve_fast_feedback(owner)
    assert token is not None
    assert runtime.commit_fast_feedback(owner, (token,))
    predicted_direct, predicted_expansion = runtime.predict_links_batch(
        (features,)
    )[0]
    direct = predicted_direct if direct_prediction is None else direct_prediction
    expansion = (
        predicted_expansion
        if expansion_prediction is None
        else expansion_prediction
    )
    return SelectedDiscoveryFeedback(
        url_id=url_id,
        submission_index=0,
        history=FastFeedbackHistory.NEW,
        selection_branch=FastFeedbackSelectionBranch.HISTORY,
        features=features,
        direct_prediction=direct,
        expansion_prediction=expansion,
        frozen_child_values=(float(direct.expected_value),),
        grounded_child_values=(),
        selected_frozen_index=0,
        selected_was_prediction_top1=True,
        top_dominance=1.0,
        reservation_token=token,
    )


def _ticket_with_exact_parent(
    runtime: CoordinatorLearningRuntime,
    *,
    features: FeatureVector,
) -> FastFeedbackTicket:
    direct, expansion = runtime.predict_links_batch((features,))[0]
    return FastFeedbackTicket(
        url_id=51,
        attempt_id=1,
        current_features=features.indices,
        direct_prediction=direct,
        expansion_prediction=expansion,
        parent_frame=OneHopParentFrame(
            parent_features=(52,),
            frozen_child_values=(0.2,),
            selected_index=0,
            selected_was_prediction_top1=True,
            top_dominance=1.0,
            served_expansion_prediction=replace(expansion, trust=0.8),
            exact_after_selected=True,
            existing_exact_trust=0.9,
        ),
    )
@pytest.mark.parametrize("mode", tuple(LearningMode))
def test_mode_matrix_controls_prediction_update_and_decision_policy(
    tmp_path: Path,
    mode: LearningMode,
) -> None:
    runtime = _runtime(tmp_path, mode)
    features = FeatureVector((1, 3))

    snapshot = runtime.status_lineage()
    decision_policy = snapshot.decision_policy
    assert decision_policy is not None
    assert decision_policy.mode == mode.value
    assert decision_policy.predicts is mode.predicts
    assert decision_policy.updates is mode.updates
    assert decision_policy.changes_admission is mode.changes_admission
    assert decision_policy.gates_sweep is mode.gates_sweep
    assert decision_policy.uses_expansion_value is mode.uses_expansion_value
    assert len(snapshot.families) == (0 if mode is LearningMode.DISABLED else 3)

    page = runtime.predict_page(features)
    direct, expansion = runtime.predict_links_batch((features,))[0]
    assert page.available is mode.predicts
    assert direct.available is mode.predicts
    assert expansion.available is mode.predicts

    if direct.available:
        assert runtime.record_link_direct(_direct_decision(direct)) is mode.updates
    runtime.close()


def test_disabled_or_invalid_policy_never_constructs_checkpoint_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = replace(load_topic_learning_policy(), mode=LearningMode.DISABLED)
    monkeypatch.setattr(
        coordinator_module,
        "load_topic_learning_policy",
        lambda _path=None: policy,
    )

    def forbidden_store(_path: object) -> object:
        raise AssertionError("disabled learning constructed a checkpoint store")

    monkeypatch.setattr(
        coordinator_module,
        "FamilyCheckpointStore",
        forbidden_store,
    )
    rebuild_calls = 0

    def forbidden_rebuild():
        nonlocal rebuild_calls
        rebuild_calls += 1
        raise AssertionError("disabled learning read page rebuild samples")

    runtime = build_coordinator_learning_runtime(
        model_path=tmp_path / "unused.waft",
        checkpoint_every_updates=10,
        page_rebuild_samples=forbidden_rebuild,
    )
    assert runtime.enabled is False
    assert runtime.fast_feedback_lane is None
    assert runtime.status_snapshot().disabled is True
    assert rebuild_calls == 0

    def invalid_policy(_path: object = None) -> object:
        raise PolicyError("invalid policy")

    monkeypatch.setattr(
        coordinator_module,
        "load_topic_learning_policy",
        invalid_policy,
    )
    degraded = build_coordinator_learning_runtime(
        model_path=tmp_path / "also-unused.waft",
        checkpoint_every_updates=10,
    )
    status = degraded.status_snapshot()
    assert status.disabled is True
    assert status.degraded is True
    assert status.error_kind == "PolicyError"
    assert tuple(tmp_path.iterdir()) == ()


def test_batch_prediction_is_bounded_ordered_and_family_independent(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    batch = (
        FeatureVector((1,)),
        FeatureVector((2, 4)),
        FeatureVector(()),
    )

    predictions = runtime.predict_links_batch(batch)

    assert len(predictions) == len(batch)
    direct_lineages = {pair[0].model_lineage for pair in predictions}
    expansion_lineages = {pair[1].model_lineage for pair in predictions}
    assert len(direct_lineages) == 1
    assert len(expansion_lineages) == 1
    assert direct_lineages.isdisjoint(expansion_lineages)
    with pytest.raises(TypeError, match="tuple"):
        runtime.predict_links_batch(list(batch))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="item limit"):
        runtime.predict_links_batch(
            (FeatureVector(()),) * (LEARNING_RPC_BATCH_MAX_ITEMS + 1)
        )
    runtime.close()


def test_direct_and_expansion_accept_their_own_independent_lineage(
    tmp_path: Path,
) -> None:
    families = ModelFamilies(
        page_direct=create_model_family(
            ModelFamilyName.PAGE_DIRECT,
            lineage_token="page-lineage",
        ),
        html_link_direct=create_model_family(
            ModelFamilyName.HTML_LINK_DIRECT,
            lineage_token="direct-lineage",
        ),
        html_link_one_hop_expansion=create_model_family(
            ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION,
            lineage_token="expansion-lineage",
        ),
    )
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        families=families,
    )
    features = FeatureVector((7, 11))
    direct, expansion = runtime.predict_links_batch((features,))[0]

    assert direct.model_lineage == families.html_link_direct.lineage
    assert expansion.model_lineage == (
        families.html_link_one_hop_expansion.lineage
    )
    assert runtime.record_link_direct(
        _direct_decision(direct, features=features.indices)
    )
    assert runtime.record_expansion(
        OneHopSettlementDecision(
            OneHopSettlementKind.EXACT_UPDATE,
            features.indices,
            target_value=0.8,
            sample_weight=1.0,
            served_prediction=expansion,
        )
    )
    assert families.html_link_direct.update_counter == 1
    assert families.html_link_one_hop_expansion.update_counter == 1
    assert families.page_direct.update_counter == 0
    runtime.close()


def test_served_prediction_accepts_finite_staleness_and_rejects_bad_lineage(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector((13,))
    direct = runtime.predict_links_batch((features,))[0][0]
    family = runtime.families.html_link_direct  # type: ignore[union-attr]
    family.update(features.indices, 0.25)

    assert runtime.record_link_direct(
        _direct_decision(direct, features=features.indices)
    )
    with pytest.raises(ValueError, match="incompatible"):
        runtime.record_link_direct(
            _direct_decision(
                replace(direct, model_lineage="foreign-lineage"),
                features=features.indices,
            )
        )

    current = family.update_counter
    with pytest.raises(ValueError, match="staleness"):
        runtime.record_link_direct(
            _direct_decision(
                replace(direct, served_update_counter=current + 1),
                features=features.indices,
            )
        )

    family.ensemble.sample_count = MAX_SERVED_UPDATE_STALENESS + 1
    try:
        with pytest.raises(ValueError, match="staleness"):
            runtime.record_link_direct(
                _direct_decision(direct, features=features.indices)
            )
    finally:
        family.ensemble.sample_count = current
    runtime.close()


def test_stale_settlement_calibrates_with_request_time_model_confidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector((15,))
    served = runtime.predict_links_batch((features,))[0][0]
    family = runtime.families.html_link_direct  # type: ignore[union-attr]
    family.update((16,), 0.0)
    assert served.served_update_counter == 0
    assert family.update_counter == 1
    assert served.model_confidence is not None

    recomputed_confidence = (
        0.123 if served.model_confidence != 0.123 else 0.987
    )
    original_predict = ModelFamily.predict

    def changed_predict(
        owner: ModelFamily,
        values: object,
        *,
        global_readiness: float | None = None,
    ):
        prediction = original_predict(
            owner,
            values,  # type: ignore[arg-type]
            global_readiness=global_readiness,
        )
        if owner is family:
            return replace(
                prediction,
                model_confidence=recomputed_confidence,
            )
        return prediction

    observed: list[float | None] = []
    calibration_type = type(family.calibration)
    original_observe = calibration_type.observe_update

    def observe(owner: object, **kwargs: object) -> None:
        observed.append(kwargs.get("confidence"))  # type: ignore[arg-type]
        original_observe(owner, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ModelFamily, "predict", changed_predict)
    monkeypatch.setattr(calibration_type, "observe_update", observe)

    assert runtime.record_link_direct(
        _direct_decision(served, features=features.indices)
    )
    assert observed == [served.model_confidence]
    assert observed != [recomputed_confidence]
    runtime.close()


def test_zero_weight_is_a_real_noop(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector((17,))
    direct = runtime.predict_links_batch((features,))[0][0]

    assert runtime.record_link_direct(
        _direct_decision(
            direct,
            features=features.indices,
            sample_weight=0.0,
        )
    ) is False
    assert runtime.observation_snapshot()["direct_updates"] == 0
    runtime.close()


def test_page_rebuild_atomically_replaces_only_page_family_and_persists(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    families = runtime.families
    store = runtime.checkpoint_store
    assert families is not None
    assert store is not None
    old_page = families.page_direct
    direct_family = families.html_link_direct
    expansion_family = families.html_link_one_hop_expansion
    direct_prediction = runtime.predict_links_batch((FeatureVector((71,)),))[0][0]
    assert runtime.record_link_direct(
        _direct_decision(direct_prediction, features=(71,))
    )
    samples = (
        PageDirectRebuildSample(
            label_id=10,
            url_id=20,
            features=FeatureVector((3, 7)),
            target=1.0,
            sample_weight=1.0,
        ),
        PageDirectRebuildSample(
            label_id=11,
            url_id=21,
            features=FeatureVector((5, 9)),
            target=0.0,
            sample_weight=0.6,
        ),
    )

    assert runtime.rebuild_page_family(lambda: samples) is True

    rebuilt = families.page_direct
    assert rebuilt is not old_page
    assert rebuilt.lineage != old_page.lineage
    assert rebuilt.update_counter == 2
    assert families.html_link_direct is direct_family
    assert families.html_link_direct.update_counter == 1
    assert families.html_link_one_hop_expansion is expansion_family
    manifest = store.read_manifest(ModelFamilyName.PAGE_DIRECT)
    assert manifest is not None
    assert manifest.lineage == rebuilt.lineage
    assert manifest.sample_count == 2
    metrics = runtime.observation_snapshot()
    assert metrics["page_rebuilds"] == 1
    assert metrics["page_rebuild_samples"] == 2
    runtime.close()


def test_page_rebuild_failure_keeps_the_previous_family_unpublished(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    families = runtime.families
    store = runtime.checkpoint_store
    assert families is not None
    assert store is not None
    previous = families.page_direct

    def broken_samples():
        yield PageDirectRebuildSample(
            label_id=12,
            url_id=22,
            features=FeatureVector((11,)),
            target=0.4,
            sample_weight=1.0,
        )
        raise OSError("authoritative page stream failed")

    with pytest.raises(OSError, match="authoritative page stream failed"):
        runtime.rebuild_page_family(broken_samples)

    assert families.page_direct is previous
    assert type(
        store.read_manifest(ModelFamilyName.PAGE_DIRECT)
    ) is FamilyCheckpointUnavailable
    assert runtime.observation_snapshot()["page_rebuilds"] == 0
    runtime.close()


def test_startup_page_rebuild_is_fresh_and_never_replays_over_checkpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = replace(load_topic_learning_policy(), mode=LearningMode.TRAINING)
    monkeypatch.setattr(
        coordinator_module,
        "load_topic_learning_policy",
        lambda _path=None: policy,
    )
    model_path = tmp_path / "startup-rebuild.waft"
    store = FamilyCheckpointStore(model_path)
    old = ModelFamilies.fresh()
    for index in range(3):
        old.page_direct.update((100 + index,), float(index % 2))
    old.html_link_direct.update((200,), 1.0)
    old_page_manifest = store.save_family(old.page_direct)
    link_manifest = store.save_family(old.html_link_direct)
    samples = (
        PageDirectRebuildSample(
            label_id=20,
            url_id=30,
            features=FeatureVector((13,)),
            target=1.0,
            sample_weight=1.0,
        ),
        PageDirectRebuildSample(
            label_id=21,
            url_id=31,
            features=FeatureVector((17,)),
            target=0.4,
            sample_weight=0.8,
        ),
    )

    first = build_coordinator_learning_runtime(
        model_path=model_path,
        checkpoint_every_updates=100,
        page_rebuild_samples=lambda: samples,
    )
    assert first.families is not None
    assert first.families.page_direct.update_counter == 2
    assert first.families.page_direct.lineage != old_page_manifest.lineage
    assert first.families.html_link_direct.lineage == link_manifest.lineage
    first.close()

    second = build_coordinator_learning_runtime(
        model_path=model_path,
        checkpoint_every_updates=100,
        page_rebuild_samples=lambda: samples,
    )
    assert second.families is not None
    assert second.families.page_direct.update_counter == 2
    assert second.families.html_link_direct.lineage == link_manifest.lineage
    assert store.read_manifest(ModelFamilyName.PAGE_DIRECT).sample_count == 2  # type: ignore[union-attr]
    second.close()


def test_startup_page_rebuild_failure_is_degraded_with_a_fresh_page_head(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = replace(load_topic_learning_policy(), mode=LearningMode.TRAINING)
    monkeypatch.setattr(
        coordinator_module,
        "load_topic_learning_policy",
        lambda _path=None: policy,
    )
    model_path = tmp_path / "failed-rebuild.waft"
    store = FamilyCheckpointStore(model_path)
    stale = ModelFamilies.fresh().page_direct
    stale.update((23,), 1.0)
    stale_manifest = store.save_family(stale)
    links = ModelFamilies.fresh().html_link_direct
    links.update((31,), 1.0)
    link_manifest = store.save_family(links)
    predictor = DurablePageModelPredictor(store)
    assert predictor.predict_page(FeatureVector((23,))) is not None

    def fail_source():
        raise OSError("page labels unavailable")

    runtime = build_coordinator_learning_runtime(
        model_path=model_path,
        checkpoint_every_updates=100,
        page_rebuild_samples=fail_source,
    )

    assert runtime.families is not None
    assert runtime.families.page_direct.update_counter == 0
    assert runtime.families.page_direct.lineage != stale_manifest.lineage
    unavailable = store.read_manifest(ModelFamilyName.PAGE_DIRECT)
    assert type(unavailable) is FamilyCheckpointUnavailable
    assert predictor.predict_page(FeatureVector((23,))) is None
    preserved_link = store.read_manifest(ModelFamilyName.HTML_LINK_DIRECT)
    assert preserved_link == link_manifest
    status = runtime.status_snapshot()
    assert status.degraded is True
    assert status.error_kind == "OSError"
    runtime.close()


def test_empty_authoritative_rebuild_keeps_page_checkpoint_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = replace(load_topic_learning_policy(), mode=LearningMode.TRAINING)
    monkeypatch.setattr(
        coordinator_module,
        "load_topic_learning_policy",
        lambda _path=None: policy,
    )
    model_path = tmp_path / "empty-rebuild.waft"
    store = FamilyCheckpointStore(model_path)
    stale = ModelFamilies.fresh().page_direct
    stale.update((29,), 1.0)
    stale_manifest = store.save_family(stale)

    runtime = build_coordinator_learning_runtime(
        model_path=model_path,
        checkpoint_every_updates=100,
        page_rebuild_samples=lambda: (),
    )

    assert runtime.families is not None
    rebuilt = runtime.families.page_direct
    manifest = store.read_manifest(ModelFamilyName.PAGE_DIRECT)
    assert rebuilt.update_counter == 0
    assert rebuilt.lineage != stale_manifest.lineage
    assert type(manifest) is FamilyCheckpointUnavailable
    assert runtime.observation_snapshot()["page_rebuilds"] == 1
    assert runtime.observation_snapshot()["page_rebuild_samples"] == 0
    runtime.close()


def test_partial_startup_page_stream_leaves_tombstone_and_link_checkpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = replace(load_topic_learning_policy(), mode=LearningMode.TRAINING)
    monkeypatch.setattr(
        coordinator_module,
        "load_topic_learning_policy",
        lambda _path=None: policy,
    )
    model_path = tmp_path / "partial-rebuild.waft"
    store = FamilyCheckpointStore(model_path)
    stale = ModelFamilies.fresh().page_direct
    stale.update((37,), 1.0)
    store.save_family(stale)
    link = ModelFamilies.fresh().html_link_one_hop_expansion
    link.update((41,), 0.4)
    link_manifest = store.save_family(link)

    def partial_stream():
        yield PageDirectRebuildSample(
            label_id=1,
            url_id=1,
            features=FeatureVector((43,)),
            target=1.0,
            sample_weight=1.0,
        )
        raise OSError("page stream interrupted")

    runtime = build_coordinator_learning_runtime(
        model_path=model_path,
        checkpoint_every_updates=100,
        page_rebuild_samples=partial_stream,
    )

    assert runtime.families is not None
    assert runtime.families.page_direct.update_counter == 0
    assert runtime.status_snapshot().degraded is True
    assert type(
        store.read_manifest(ModelFamilyName.PAGE_DIRECT)
    ) is FamilyCheckpointUnavailable
    assert (
        store.read_manifest(ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION)
        == link_manifest
    )
    runtime.close()


def test_operation_capacity_lease_is_atomic_until_ticket_conversion(
    tmp_path: Path,
) -> None:
    base = load_topic_learning_policy()
    policy = replace(
        base,
        mode=LearningMode.TRAINING,
        fast_feedback=replace(
            base.fast_feedback,
            capacity=1,
            max_burst=1,
        ),
    )
    runtime = CoordinatorLearningRuntime(
        policy=policy,
        checkpoint_store=FamilyCheckpointStore(tmp_path / "lease.waft"),
        families=ModelFamilies.fresh(),
        checkpoint_every_updates=100,
    )
    owner = object()
    foreign_owner = object()

    token = runtime.reserve_fast_feedback(owner)
    assert token is not None
    assert runtime.reserve_fast_feedback(foreign_owner) is None
    assert runtime.cancel_fast_feedback(foreign_owner, token) is False
    assert runtime.cancel_fast_feedback(owner, token) is True

    token = runtime.reserve_fast_feedback(owner)
    assert token is not None
    assert runtime.commit_fast_feedback(owner, (token,)) is True
    features = FeatureVector((31,))
    direct, expansion = runtime.predict_links_batch((features,))[0]
    discovery = SelectedDiscoveryFeedback(
        url_id=41,
        submission_index=0,
        history=FastFeedbackHistory.NEW,
        selection_branch=FastFeedbackSelectionBranch.HISTORY,
        features=features,
        direct_prediction=direct,
        expansion_prediction=expansion,
        frozen_child_values=(float(direct.expected_value),),
        grounded_child_values=(),
        selected_frozen_index=0,
        selected_was_prediction_top1=True,
        top_dominance=1.0,
        reservation_token=token,
    )

    assert runtime.settle_process_result(
        url_id=1,
        result=ProcessUrlResult.completed(page_reward=1.0),
        known_commit=True,
        page_observation=None,
        discoveries=(discovery,),
        summaries=(),
        summaries_complete=True,
    ) == (LanePushResult.ACCEPTED,)
    assert runtime.contains_fast_url(discovery.url_id)
    dispatch = runtime.reserve_fast(ordinary_backlog=False)
    assert dispatch is not None
    assert runtime.permit_fast_retry(
        dispatch.url_id,
        ordinary_backlog=True,
    ) is False
    assert runtime.permit_fast_retry(
        dispatch.url_id,
        ordinary_backlog=False,
    ) is True
    with pytest.raises(RuntimeError, match="stale or foreign"):
        runtime.permit_fast_retry(99, ordinary_backlog=False)
    runtime.settle_process_result(
        url_id=dispatch.url_id,
        result=ProcessUrlResult.completed(page_reward=1.0),
        known_commit=True,
        page_observation=None,
        discoveries=(),
        summaries=(),
        summaries_complete=True,
    )
    assert runtime.families.html_link_direct.update_counter == 0  # type: ignore[union-attr]
    assert runtime.fast_feedback_live_count == 0
    runtime.close()


def test_invalid_page_does_not_block_independent_exact_e1_settlement(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector((33,))
    direct, expansion = runtime.predict_links_batch((features,))[0]
    discovery = _reserved_discovery(
        runtime,
        url_id=42,
        features=features,
        direct_prediction=direct,
        expansion_prediction=replace(expansion, trust=0.5),
    )
    assert runtime.settle_process_result(
        url_id=1,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=None,
        discoveries=(discovery,),
        summaries=(),
        summaries_complete=True,
    ) == (LanePushResult.ACCEPTED,)
    dispatch = runtime.reserve_fast(ordinary_backlog=False)
    assert dispatch is not None

    page_prediction = replace(
        runtime.predict_page(features),
        expected_value=0.4,
        trust=0.3,
        model_lineage="foreign-page-lineage",
    )
    exact = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=0,
        authoritative_children=(),
    )
    runtime.settle_process_result(
        url_id=dispatch.url_id,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=PageRewardObservation(
            value=0.4,
            trust=0.3,
            source=PageRewardSource.PAGE_MODEL,
            served_prediction=page_prediction,
        ),
        discoveries=(),
        summaries=(exact,),
        summaries_complete=True,
    )

    families = runtime.families
    assert families is not None
    assert families.html_link_direct.update_counter == 0
    assert families.html_link_one_hop_expansion.update_counter == 1
    assert runtime.fast_feedback_live_count == 0
    assert runtime.status_snapshot().degraded is True
    runtime.close()


def test_multiple_helper_calls_never_attach_a_cross_call_parent_frame(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    parent_features = FeatureVector((35,))
    parent = _reserved_discovery(
        runtime,
        url_id=44,
        features=parent_features,
    )
    assert runtime.settle_process_result(
        url_id=1,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=None,
        discoveries=(parent,),
        summaries=(),
        summaries_complete=True,
    ) == (LanePushResult.ACCEPTED,)
    dispatch = runtime.reserve_fast(ordinary_backlog=False)
    assert dispatch is not None
    child = _reserved_discovery(
        runtime,
        url_id=45,
        features=FeatureVector((36,)),
    )
    first = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=1,
        authoritative_children=((0.8, 0.9),),
    )
    second = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=1,
        authoritative_children=((0.6, 0.7),),
    )

    assert runtime.settle_process_result(
        url_id=dispatch.url_id,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=None,
        discoveries=(child,),
        summaries=(first, second),
        summaries_complete=True,
    ) == (LanePushResult.ACCEPTED,)

    lane = runtime.fast_feedback_lane
    assert lane is not None
    assert lane.frame_live_count == 0
    metrics = runtime.observation_snapshot()
    assert metrics["ambiguous_summary_operations"] == 1
    assert metrics["lower_bound_observations"] == 2
    runtime.close()


def test_failed_exact_e1_update_still_cannot_create_a_parent_frame(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    parent_features = FeatureVector((38,))
    direct, expansion = runtime.predict_links_batch((parent_features,))[0]
    parent = _reserved_discovery(
        runtime,
        url_id=46,
        features=parent_features,
        direct_prediction=direct,
        expansion_prediction=replace(
            expansion,
            trust=0.5,
            model_lineage="foreign-expansion-lineage",
        ),
    )
    assert runtime.settle_process_result(
        url_id=1,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=None,
        discoveries=(parent,),
        summaries=(),
        summaries_complete=True,
    ) == (LanePushResult.ACCEPTED,)
    dispatch = runtime.reserve_fast(ordinary_backlog=False)
    assert dispatch is not None
    child = _reserved_discovery(
        runtime,
        url_id=48,
        features=FeatureVector((40,)),
    )
    exact = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=0,
        authoritative_children=(),
    )

    assert runtime.settle_process_result(
        url_id=dispatch.url_id,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=PageRewardObservation(
            value=0.7,
            trust=1.0,
            source=PageRewardSource.HUMAN,
            authority_label_id=3,
        ),
        discoveries=(child,),
        summaries=(exact,),
        summaries_complete=True,
    ) == (LanePushResult.ACCEPTED,)

    lane = runtime.fast_feedback_lane
    assert lane is not None
    assert lane.frame_live_count == 0
    assert runtime.status_snapshot().degraded is True
    runtime.close()


def test_settlement_release_failure_does_not_strand_committed_discovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    parent = _reserved_discovery(
        runtime,
        url_id=49,
        features=FeatureVector((42,)),
    )
    assert runtime.settle_process_result(
        url_id=1,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=None,
        discoveries=(parent,),
        summaries=(),
        summaries_complete=True,
    ) == (LanePushResult.ACCEPTED,)
    dispatch = runtime.reserve_fast(ordinary_backlog=False)
    assert dispatch is not None
    child = _reserved_discovery(
        runtime,
        url_id=50,
        features=FeatureVector((44,)),
    )
    original_release = FastFeedbackSettlement.release

    def fail_after_release(
        settlement: FastFeedbackSettlement,
        reason: FastFeedbackReleaseReason = (
            FastFeedbackReleaseReason.COMPLETED_NO_UPDATE
        ),
    ) -> bool:
        original_release(settlement, reason)
        raise RuntimeError("release telemetry failed")

    monkeypatch.setattr(FastFeedbackSettlement, "release", fail_after_release)
    assert runtime.settle_process_result(
        url_id=dispatch.url_id,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=None,
        discoveries=(child,),
        summaries=(),
        summaries_complete=True,
    ) == (LanePushResult.ACCEPTED,)

    lane = runtime.fast_feedback_lane
    assert lane is not None
    assert lane.committed_lease_count == 0
    assert runtime.fast_feedback_live_count == 1
    assert runtime.status_snapshot().error_kind == "RuntimeError"
    runtime.close()


def test_begin_settlement_failure_preserves_owner_for_runner_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    selected = _reserved_discovery(
        runtime,
        url_id=55,
        features=FeatureVector((45,)),
    )
    assert runtime.settle_process_result(
        url_id=1,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=None,
        discoveries=(selected,),
        summaries=(),
        summaries_complete=True,
    ) == (LanePushResult.ACCEPTED,)
    dispatch = runtime.reserve_fast(ordinary_backlog=False)
    assert dispatch is not None
    lane = runtime.fast_feedback_lane
    assert lane is not None

    def fail_begin(_dispatch):
        raise RuntimeError("settlement ownership fault")

    monkeypatch.setattr(lane, "begin_settlement", fail_begin)
    with pytest.raises(RuntimeError, match="settlement ownership fault"):
        runtime.settle_process_result(
            url_id=dispatch.url_id,
            result=ProcessUrlResult.completed(),
            known_commit=True,
            page_observation=None,
            discoveries=(),
            summaries=(),
            summaries_complete=True,
        )

    assert runtime.release_fast(
        dispatch.url_id,
        FastFeedbackReleaseReason.LEARNING_FAILURE,
    ) is True
    assert runtime.fast_feedback_live_count == 0
    runtime.close()


def test_private_page_observation_controls_direct_target_and_weight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector((37,))
    direct, expansion = runtime.predict_links_batch((features,))[0]
    ticket = FastFeedbackTicket(
        url_id=43,
        attempt_id=1,
        current_features=features.indices,
        direct_prediction=direct,
        expansion_prediction=expansion,
    )
    observed: list[tuple[float, float]] = []
    original = ModelFamily.update

    def observe_update(
        family: ModelFamily,
        indices: object,
        reward: float,
        *,
        sample_weight: float = 1.0,
        served_prediction: object = None,
    ) -> object:
        if family.name is ModelFamilyName.HTML_LINK_DIRECT:
            observed.append((reward, sample_weight))
        return original(
            family,
            indices,  # type: ignore[arg-type]
            reward,
            sample_weight=sample_weight,
            served_prediction=served_prediction,  # type: ignore[arg-type]
        )

    monkeypatch.setattr(ModelFamily, "update", observe_update)
    reason = runtime._update_fast_ticket(
        ticket,
        result=ProcessUrlResult.completed(page_reward=1.0),
        known_commit=True,
        page_observation=PageRewardObservation(
            value=0.4,
            trust=0.3,
            source=PageRewardSource.LLM,
            authority_label_id=1,
        ),
    )

    assert reason is FastFeedbackReleaseReason.COMPLETED_DIRECT_ONLY
    assert observed == [(0.4, 0.3)]
    runtime.close()


@pytest.mark.parametrize("failure_mode", ("returned_false", "raised"))
def test_direct_head_failure_does_not_block_parent_expansion_update(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    ticket = _ticket_with_exact_parent(
        runtime,
        features=FeatureVector((53,)),
    )

    if failure_mode == "returned_false":
        monkeypatch.setattr(
            runtime,
            "record_link_direct",
            lambda _decision: False,
        )
    else:
        def fail_direct(_decision: DirectUpdateDecision) -> bool:
            raise OSError("direct head unavailable")

        monkeypatch.setattr(runtime, "record_link_direct", fail_direct)

    reason = runtime._update_fast_ticket(
        ticket,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=PageRewardObservation(
            value=0.7,
            trust=0.6,
            source=PageRewardSource.HUMAN,
            authority_label_id=4,
        ),
    )

    families = runtime.families
    assert families is not None
    assert reason is FastFeedbackReleaseReason.LEARNING_FAILURE
    assert families.html_link_direct.update_counter == 0
    assert families.html_link_one_hop_expansion.update_counter == 1
    status = runtime.status_snapshot()
    assert status.degraded is True
    assert status.error_kind == (
        "RuntimeError" if failure_mode == "returned_false" else "OSError"
    )
    runtime.close()


def test_parent_expansion_failure_does_not_erase_direct_update(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    ticket = _ticket_with_exact_parent(
        runtime,
        features=FeatureVector((54,)),
    )

    def fail_expansion(_decision: OneHopSettlementDecision) -> bool:
        raise OSError("expansion head unavailable")

    monkeypatch.setattr(runtime, "record_expansion", fail_expansion)
    reason = runtime._update_fast_ticket(
        ticket,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=PageRewardObservation(
            value=0.8,
            trust=0.7,
            source=PageRewardSource.LLM,
            authority_label_id=5,
        ),
    )

    families = runtime.families
    assert families is not None
    assert reason is FastFeedbackReleaseReason.LEARNING_FAILURE
    assert families.html_link_direct.update_counter == 1
    assert families.html_link_one_hop_expansion.update_counter == 0
    assert runtime.status_snapshot().error_kind == "OSError"
    runtime.close()


def test_page_model_observation_must_match_the_page_family_contract(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector((39,))
    page_prediction = replace(
        runtime.predict_page(features),
        expected_value=0.6,
        trust=0.4,
    )
    direct, expansion = runtime.predict_links_batch((features,))[0]
    ticket = FastFeedbackTicket(
        url_id=47,
        attempt_id=1,
        current_features=features.indices,
        direct_prediction=direct,
        expansion_prediction=replace(expansion, trust=0.5),
    )
    foreign = replace(page_prediction, model_lineage="foreign-page-lineage")

    with pytest.raises(ValueError, match="incompatible"):
        runtime._update_fast_ticket(
            ticket,
            result=ProcessUrlResult.completed(),
            known_commit=True,
            page_observation=PageRewardObservation(
                value=float(foreign.expected_value),
                trust=foreign.trust,
                source=PageRewardSource.PAGE_MODEL,
                served_prediction=foreign,
            ),
        )
    runtime.close()


def test_only_one_complete_helper_summary_can_be_exact_expansion_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector((41,))
    direct, expansion = runtime.predict_links_batch((features,))[0]
    ticket = FastFeedbackTicket(
        url_id=53,
        attempt_id=1,
        current_features=features.indices,
        direct_prediction=direct,
        expansion_prediction=replace(expansion, trust=0.5),
    )
    decisions: list[OneHopSettlementDecision] = []

    def observe_decision(
        _runtime: CoordinatorLearningRuntime,
        decision: OneHopSettlementDecision,
    ) -> bool:
        decisions.append(decision)
        return decision.updates_model

    monkeypatch.setattr(
        CoordinatorLearningRuntime,
        "record_expansion",
        observe_decision,
    )
    empty_exact = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=0,
        authoritative_children=(),
    )
    assert runtime._settle_source_summaries(
        ticket,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        summaries=(empty_exact,),
        summaries_complete=True,
    )
    assert decisions[-1].kind is OneHopSettlementKind.EXACT_UPDATE
    assert decisions[-1].target_value == 0.0

    first_call = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=1,
        authoritative_children=((0.8, 0.9),),
    )
    second_call = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=1,
        authoritative_children=((0.6, 0.7),),
    )
    decisions.clear()
    assert not runtime._settle_source_summaries(
        ticket,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        summaries=(first_call, second_call),
        summaries_complete=True,
    )
    assert [decision.kind for decision in decisions] == [
        OneHopSettlementKind.LOWER_BOUND_TELEMETRY,
        OneHopSettlementKind.LOWER_BOUND_TELEMETRY,
    ]
    assert runtime.observation_snapshot()["ambiguous_summary_operations"] == 1

    decisions.clear()
    assert not runtime._settle_source_summaries(
        ticket,
        result=ProcessUrlResult.completed(),
        known_commit=True,
        summaries=(first_call,),
        summaries_complete=False,
    )
    assert decisions[0].kind is OneHopSettlementKind.LOWER_BOUND_TELEMETRY
    runtime.close()


def test_parent_frame_uses_known_children_for_exact_and_lower_settlement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector((43,))
    direct, expansion = runtime.predict_links_batch((features,))[0]
    trusted_expansion = replace(expansion, trust=0.8)
    decisions: list[OneHopSettlementDecision] = []

    def observe_decision(
        _runtime: CoordinatorLearningRuntime,
        decision: OneHopSettlementDecision,
    ) -> bool:
        decisions.append(decision)
        return decision.updates_model

    monkeypatch.setattr(
        CoordinatorLearningRuntime,
        "record_expansion",
        observe_decision,
    )

    def ticket(*, exact: bool) -> FastFeedbackTicket:
        return FastFeedbackTicket(
            url_id=59,
            attempt_id=1 if exact else 2,
            current_features=features.indices,
            direct_prediction=direct,
            expansion_prediction=expansion,
            parent_frame=OneHopParentFrame(
                parent_features=(47,),
                frozen_child_values=(0.99, 0.2, 0.98),
                selected_index=1,
                selected_was_prediction_top1=False,
                top_dominance=0.2,
                served_expansion_prediction=trusted_expansion,
                exact_after_selected=exact,
                existing_exact_trust=0.5 if exact else None,
                grounded_child_values=(0.99, 0.98),
            ),
        )

    observation = PageRewardObservation(
        value=0.6,
        trust=0.7,
        source=PageRewardSource.HUMAN,
        authority_label_id=2,
    )
    assert runtime._update_fast_ticket(
        ticket(exact=True),
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=observation,
    ) is FastFeedbackReleaseReason.COMPLETED_EXACT
    exact_decision = decisions[-1]
    assert exact_decision.kind is OneHopSettlementKind.EXACT_UPDATE
    assert exact_decision.corrected_child_values == (0.99, 0.6, 0.98)
    assert exact_decision.sample_weight == pytest.approx(0.5)

    decisions.clear()
    assert runtime._update_fast_ticket(
        ticket(exact=False),
        result=ProcessUrlResult.completed(),
        known_commit=True,
        page_observation=observation,
    ) is FastFeedbackReleaseReason.COMPLETED_NO_UPDATE
    lower = decisions[-1]
    assert lower.kind is OneHopSettlementKind.LOWER_BOUND_TELEMETRY
    assert lower.grounded_lower_bound is not None
    selected_only = _aggregate_for_policy(runtime, (observation.value,))
    assert lower.grounded_lower_bound > selected_only
    runtime.close()


def _aggregate_for_policy(
    runtime: CoordinatorLearningRuntime,
    values: tuple[float, ...],
) -> float:
    policy = runtime.policy
    assert policy is not None
    selected = sorted(values, reverse=True)[: policy.value.aggregate_top_k]
    powered = sum(value**policy.value.aggregate_power for value in selected)
    return 1.0 - math.exp(
        -policy.value.aggregate_saturation * powered
    )


def test_automatic_checkpoint_is_per_family_and_close_does_not_rewrite_clean(
    tmp_path: Path,
) -> None:
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        checkpoint_every_updates=2,
    )
    store = runtime.checkpoint_store
    assert store is not None
    features = FeatureVector((19,))

    assert store.read_manifest(ModelFamilyName.PAGE_DIRECT) is None
    assert store.read_manifest(ModelFamilyName.HTML_LINK_DIRECT) is None

    direct = runtime.predict_links_batch((features,))[0][0]
    assert runtime.record_link_direct(
        _direct_decision(direct, features=features.indices)
    )
    assert runtime.record_link_direct(
        _direct_decision(direct, features=features.indices)
    )
    direct_manifest = store.read_manifest(ModelFamilyName.HTML_LINK_DIRECT)
    assert direct_manifest is not None
    assert direct_manifest.generation == 1
    assert direct_manifest.sample_count == 2

    runtime.close()
    assert store.read_manifest(ModelFamilyName.PAGE_DIRECT) is None
    assert store.read_manifest(ModelFamilyName.HTML_LINK_DIRECT).generation == 1  # type: ignore[union-attr]
    assert (
        store.read_manifest(ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION)
        is None
    )


def test_checkpoint_failure_degrades_without_rolling_back_model_update(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        checkpoint_every_updates=1,
    )

    def fail_checkpoint(
        _store: FamilyCheckpointStore,
        _family: object,
    ) -> object:
        raise OSError("checkpoint unavailable")

    monkeypatch.setattr(FamilyCheckpointStore, "save_family", fail_checkpoint)
    features = FeatureVector((23,))
    direct = runtime.predict_links_batch((features,))[0][0]
    assert runtime.record_link_direct(
        _direct_decision(direct, features=features.indices)
    ) is True
    status = runtime.status_snapshot()
    assert status.degraded is True
    assert status.error_kind == "OSError"
    assert runtime.observation_snapshot()["checkpoint_failures"] == 1
    runtime.close()
    assert runtime.status_snapshot().state == "stopped"
    assert runtime.observation_snapshot()["checkpoint_failures"] == 2


def test_concurrent_updates_have_one_serial_checkpoint_writer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        checkpoint_every_updates=1,
    )
    original = FamilyCheckpointStore.save_family
    guard = Lock()
    active_writers = 0
    maximum_writers = 0

    def observed_save(
        store: FamilyCheckpointStore,
        family: object,
    ) -> object:
        nonlocal active_writers, maximum_writers
        with guard:
            active_writers += 1
            maximum_writers = max(maximum_writers, active_writers)
        try:
            time.sleep(0.002)
            return original(store, family)  # type: ignore[arg-type]
        finally:
            with guard:
                active_writers -= 1

    monkeypatch.setattr(FamilyCheckpointStore, "save_family", observed_save)

    def update(index: int) -> bool:
        features = FeatureVector((100 + index,))
        direct = runtime.predict_links_batch((features,))[0][0]
        return runtime.record_link_direct(
            _direct_decision(
                direct,
                features=features.indices,
                reward=float(index % 2),
            )
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(update, range(12)))

    manifest = runtime.checkpoint_store.read_manifest(  # type: ignore[union-attr]
        ModelFamilyName.HTML_LINK_DIRECT
    )
    assert manifest is not None
    assert manifest.sample_count == 12
    assert manifest.generation == 12
    assert maximum_writers == 1
    runtime.close()


def test_rpc_deadline_survives_checkpoint_lock_and_fast_lease_is_independent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        checkpoint_every_updates=1,
    )
    features = FeatureVector((211,))
    direct = runtime.predict_links_batch((features,))[0][0]
    original = FamilyCheckpointStore.save_family
    checkpoint_entered = Event()
    release_checkpoint = Event()
    writer_outcome: list[object] = []

    def blocked_save(
        store: FamilyCheckpointStore,
        family: ModelFamily,
    ) -> object:
        checkpoint_entered.set()
        if not release_checkpoint.wait(timeout=2):
            raise TimeoutError("test checkpoint was not released")
        return original(store, family)

    monkeypatch.setattr(FamilyCheckpointStore, "save_family", blocked_save)

    def update() -> None:
        try:
            writer_outcome.append(
                runtime.record_link_direct(
                    _direct_decision(direct, features=features.indices)
                )
            )
        except BaseException as failure:  # pragma: no cover - assertion below.
            writer_outcome.append(failure)

    writer = Thread(target=update)
    writer.start()
    assert checkpoint_entered.wait(timeout=1)
    try:
        started = time.monotonic()
        page = runtime.predict_page(
            features,
            deadline=started + 0.02,
        )
        assert page == LearningPrediction.unavailable()
        assert time.monotonic() - started < 0.15

        started = time.monotonic()
        status = runtime.status_lineage(deadline=started + 0.02)
        assert status.families == ()
        assert status.decision_policy is None
        assert time.monotonic() - started < 0.15

        owner = object()
        started = time.monotonic()
        token = runtime.reserve_fast_feedback(
            owner,
            deadline=started + 0.1,
        )
        assert token is not None
        assert time.monotonic() - started < 0.05
        assert runtime.cancel_fast_feedback(
            owner,
            token,
            deadline=time.monotonic() + 0.1,
        )
    finally:
        release_checkpoint.set()
        writer.join(timeout=2)
        runtime.close()

    assert not writer.is_alive()
    assert writer_outcome == [True]


def test_concurrent_close_is_idempotent_and_checkpoints_once(
    tmp_path: Path,
) -> None:
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        checkpoint_every_updates=100,
    )
    features = FeatureVector((29,))
    direct = runtime.predict_links_batch((features,))[0][0]
    assert runtime.record_link_direct(
        _direct_decision(direct, features=features.indices)
    )
    barrier = Barrier(8)

    def close(_index: int) -> None:
        barrier.wait()
        runtime.close()

    with ThreadPoolExecutor(max_workers=8) as pool:
        tuple(pool.map(close, range(8)))

    manifest = runtime.checkpoint_store.read_manifest(  # type: ignore[union-attr]
        ModelFamilyName.HTML_LINK_DIRECT
    )
    assert manifest is not None
    assert manifest.generation == 1
    assert runtime.status_snapshot().state == "stopped"
    with pytest.raises(RuntimeError, match="closed"):
        runtime.predict_page(FeatureVector(()))
