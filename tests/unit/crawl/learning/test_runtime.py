from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event, Lock, Thread
from types import SimpleNamespace
import math
import time

import pytest
from tests.helpers.learning_features import link_features, page_features
from site_package_sdk import FeatureVector, LearningPrediction

import aichiver.crawl.learning.runtime as coordinator_module
from aichiver.crawl.learning.runtime import (
    MAX_SERVED_UPDATE_STALENESS,
    CoordinatorLearningRuntime,
    build_coordinator_learning_runtime,
)
from aichiver.learning.discovery.policy import (
    LearningMode,
    PolicyError,
    load_topic_learning_policy,
)
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import (
    ModelFamilies,
    ModelFamily,
    ModelFamilyName,
    create_model_family,
)
from aichiver.crawl.learning.discovery_feedback import (
    MAX_DISCOVERY_ELIGIBLE_CHILDREN,
    DiscoveryFeedbackSummary,
    SelectedDiscoveryFeedback,
)
from aichiver.crawl.frontier.fast_feedback import (
    DirectUpdateDecision,
    FastFeedbackTicket,
    OneHopParentFrame,
    OneHopSettlementDecision,
    OneHopSettlementKind,
)
from aichiver.page_reward import (
    PageRewardObservation,
    PageRewardSource,
)
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.discovery.features import FeatureNamespace
from aichiver.learning.discovery.link_features import link_feature_index
from aichiver.learning.feature_keys import PAGE_FEATURE_FAMILY, encode_feature_key
from aichiver.learning.topic.features import PageFeatureChannel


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
        checkpoint_store=FamilyCheckpointStore(tmp_path / mode.value),
        families=ModelFamilies.fresh() if families is None else families,
        checkpoint_every_updates=checkpoint_every_updates,
    )


@pytest.mark.parametrize("mode", tuple(LearningMode))
def test_fast_queue_ingress_does_not_require_models_or_training(tmp_path, mode):
    runtime = _runtime(tmp_path, mode)
    queued = []
    runtime.bind_fast_ingress(lambda url_id: queued.append(url_id) or True)
    try:
        runtime.submit_discovery(None, (41,), (), ())
        assert queued == [41]
        assert runtime._fast_tickets == {}
        runtime.submit_discovery(41, (), (), ())
        assert runtime._fast_tickets == {}
    finally:
        runtime.close()


def _direct_decision(
    prediction: LearningPrediction,
    *,
    features: tuple[int, ...] = link_features(1, 3),
    reward: float = 0.75,
    sample_weight: float = 1.0,
) -> DirectUpdateDecision:
    return DirectUpdateDecision(
        features=features,
        target_value=(reward, 0.0, 1.0 - reward),
        sample_weight=sample_weight,
        served_prediction=prediction,
    )


def _discovery(
    runtime: CoordinatorLearningRuntime,
    *,
    url_id: int,
    features: FeatureVector,
    direct_prediction: LearningPrediction | None = None,
    expansion_prediction: LearningPrediction | None = None,
) -> SelectedDiscoveryFeedback:
    predicted_direct, predicted_expansion, predicted_discovery = runtime.predict_links_batch(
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
        features=features,
        direct_prediction=direct,
        expansion_prediction=expansion,
        discovery_prediction=predicted_discovery,
        grounded_child_values=(),
    )


def _ticket_with_exact_parent(
    runtime: CoordinatorLearningRuntime,
    *,
    features: FeatureVector,
) -> FastFeedbackTicket:
    direct, expansion, discovery = runtime.predict_links_batch((features,))[0]
    return FastFeedbackTicket(
        url_id=51,
        current_features=features.indices,
        direct_prediction=direct,
        expansion_prediction=expansion,
        parent_frame=OneHopParentFrame(
            parent_features=link_features(52),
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
    features = FeatureVector(link_features(1, 3))

    snapshot = runtime.status_lineage()
    decision_policy = snapshot.decision_policy
    assert decision_policy is not None
    assert decision_policy.mode == mode.value
    assert decision_policy.predicts is mode.predicts
    assert decision_policy.updates is mode.updates
    assert decision_policy.changes_admission is mode.changes_admission
    assert decision_policy.gates_sweep is mode.gates_sweep
    assert decision_policy.uses_expansion_value is mode.uses_expansion_value
    assert len(snapshot.families) == (0 if mode is LearningMode.DISABLED else 4)

    page = runtime.predict_page(FeatureVector(page_features(1, 3)))
    direct, expansion, discovery = runtime.predict_links_batch((features,))[0]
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
    runtime = build_coordinator_learning_runtime(
        checkpoint_dir=tmp_path / "unused",
        checkpoint_every_updates=10,
    )
    assert runtime.enabled is False
    assert runtime.status_snapshot() == {
        "state": "ready", "mode": "disabled", "error_kind": None,
        "families": [], "pending_fast_tickets": 0, "pending_fast_ticket_limit": 4096,
        "sampling": None, "lexicon": None,
    }

    def invalid_policy(_path: object = None) -> object:
        raise PolicyError("invalid policy")

    monkeypatch.setattr(
        coordinator_module,
        "load_topic_learning_policy",
        invalid_policy,
    )
    degraded = build_coordinator_learning_runtime(
        checkpoint_dir=tmp_path / "also-unused",
        checkpoint_every_updates=10,
    )
    assert degraded.status_snapshot() == {
        "state": "ready", "mode": "disabled", "error_kind": "PolicyError",
        "families": [], "pending_fast_tickets": 0, "pending_fast_ticket_limit": 4096,
        "sampling": None, "lexicon": None,
    }
    assert tuple(tmp_path.iterdir()) == ()


def test_batch_prediction_is_bounded_ordered_and_family_independent(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    batch = (
        FeatureVector(link_features(1)),
        FeatureVector(link_features(2, 4)),
        FeatureVector(()),
    )

    predictions = runtime.predict_links_batch(batch)

    assert len(predictions) == len(batch)
    direct_lineages = {pair[0].model_lineage for pair in predictions}
    expansion_lineages = {pair[1].model_lineage for pair in predictions}
    assert len(direct_lineages) == 1
    assert len(expansion_lineages) == 1
    assert direct_lineages.isdisjoint(expansion_lineages)
    oversized = runtime.predict_links_batch((FeatureVector(()),) * (MAX_DISCOVERY_ELIGIBLE_CHILDREN + 1))
    assert not any(direct.available or expansion.available for direct, expansion, discovery in oversized)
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
        html_link_discovery=create_model_family(ModelFamilyName.HTML_LINK_DISCOVERY),
    )
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        families=families,
    )
    features = FeatureVector(link_features(7, 11))
    direct, expansion, discovery = runtime.predict_links_batch((features,))[0]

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


def test_feedback_uses_saved_prediction_without_new_serving_pass(tmp_path, monkeypatch) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(link_features(13))
    served = runtime.predict_links_batch((features,))[0][0]
    family = runtime.families.html_link_direct
    monkeypatch.setattr(ModelFamily, "predict", lambda *_args: pytest.fail(
        "feedback must use the prediction saved at serving time",
    ))

    assert runtime.record_link_direct(_direct_decision(served, features=features.indices))
    assert family.update_counter == 1
    calibration = family.calibration.report()
    assert calibration["reward"]["prediction_mean"] == served.expected_value
    runtime.close()


def test_served_prediction_accepts_finite_staleness_and_rejects_bad_lineage(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(link_features(13))
    direct = runtime.predict_links_batch((features,))[0][0]
    family = runtime.families.html_link_direct  # type: ignore[union-attr]
    family.update(features.indices, (0.25, 0.0, 0.75))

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
    features = FeatureVector(link_features(15))
    served = runtime.predict_links_batch((features,))[0][0]
    family = runtime.families.html_link_direct  # type: ignore[union-attr]
    family.update(link_features(16), (0.0, 0.0, 1.0))
    assert served.served_update_counter == 0
    assert family.update_counter == 1
    assert served.model_confidence is not None

    recomputed_confidence = (
        0.123 if served.model_confidence != 0.123 else 0.987
    )
    original_predict = ModelFamily.predict

    def changed_predict(owner: ModelFamily, values: object):
        prediction = original_predict(owner, values)  # type: ignore[arg-type]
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
    features = FeatureVector(link_features(17))
    direct = runtime.predict_links_batch((features,))[0][0]

    assert runtime.record_link_direct(
        _direct_decision(
            direct,
            features=features.indices,
            sample_weight=0.0,
        )
    ) is False
    assert runtime.families.html_link_direct.update_counter == 0
    runtime.close()


def test_review_prediction_serves_only_a_trained_live_page_head(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(page_features(3, 7))
    assert runtime.review_page_prediction(features) is None

    assert runtime.record_page_label(features, (1.0, 0.0, 0.0))

    prediction = runtime.review_page_prediction(features)
    assert prediction is not None
    assert prediction == runtime.families.page_direct.predict(features.indices)
    assert prediction.served_update_counter == 1
    runtime.close()
    assert runtime.review_page_prediction(features) is None
    disabled = _runtime(tmp_path, LearningMode.DISABLED)
    assert disabled.review_page_prediction(features) is None


def test_streamed_page_labels_apply_immediately_and_corrections_are_new_events(tmp_path) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(page_features(3, 7))
    family = runtime.families.page_direct
    lineage = family.lineage
    for _ in range(8):
        served = runtime.predict_page(features)
        assert runtime.record_page_label(features, (1.0, 0.0, 0.0), prediction=served)
    positive = runtime.predict_page(features).class_probabilities
    assert positive[0] > positive[2]
    # A revised label contributes another online event; old gradients are not replayed or undone.
    for _ in range(8):
        served = runtime.predict_page(features)
        assert runtime.record_page_label(features, (0.0, 0.0, 1.0), prediction=served)
    corrected = runtime.predict_page(features).class_probabilities
    assert corrected[2] > positive[2]
    assert runtime.families.page_direct is family
    assert family.lineage == lineage
    assert family.update_counter == family.calibration.independent_updates == 16
    assert runtime.families.html_link_direct.update_counter == 0
    runtime.close()
    restored = runtime.checkpoint_store.load_family(ModelFamilyName.PAGE_DIRECT)
    assert restored.predict(features.indices).class_probabilities == corrected


def test_page_calibration_uses_frozen_base_probabilities_before_lexical_fusion(tmp_path) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(page_features(13))
    served = runtime.predict_page(features)
    fused = replace(
        served, expected_value=0.99,
        class_probabilities=(0.98, 0.01, 0.01),
        base_class_probabilities=served.class_probabilities,
        lexical_score=0.99, fusion_weight=0.95,
    )
    runtime.record_page_label(features, (0.0, 1.0, 0.0), prediction=fused)
    report = runtime.families.page_direct.calibration.report()
    assert report["reward"]["prediction_mean"] == pytest.approx(sum(served.class_probabilities[:2]))
    assert report["classes"]["log_loss"] == pytest.approx(-math.log(served.class_probabilities[1]))
    runtime.close()


def test_startup_restores_streaming_state_without_replaying_samples(tmp_path, monkeypatch) -> None:
    policy = replace(load_topic_learning_policy(), mode=LearningMode.TRAINING)
    monkeypatch.setattr(coordinator_module, "load_topic_learning_policy", lambda _path=None: policy)
    original = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(page_features(31))
    for target in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0)):
        original.record_page_label(features, target, prediction=original.predict_page(features))
    expected = original.predict_page(features)
    original.close()
    for _ in range(2):
        restored = build_coordinator_learning_runtime(
            checkpoint_dir=tmp_path / LearningMode.TRAINING.value,
            checkpoint_every_updates=100,
        )
        assert restored.predict_page(features) == expected
        assert restored.families.page_direct.update_counter == 2
        restored.close()


def test_committed_discoveries_enter_the_shared_frontier_and_train_their_own_result(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    queued: list[int] = []
    runtime.bind_fast_ingress(lambda url_id: queued.append(url_id) is None)
    child = _discovery(runtime, url_id=41, features=FeatureVector(link_features(31)))
    runtime.submit_discovery(None, (child.url_id,), (child,), ())
    assert queued == [41]
    assert set(runtime._fast_tickets) == {41}

    runtime.submit_discovery(
        41, (), (), (),
        PageRewardObservation(
            value=0.4, trust=0.3,
            source=PageRewardSource.LLM, authority_label_id=1,
            class_probabilities=(0.4, 0.0, 0.6),
        ),
    )
    assert runtime.families.html_link_direct.update_counter == 1
    assert runtime._fast_tickets == {}
    runtime.close()


@pytest.mark.parametrize("outcome", ("skipped", "deferred"))
def test_normal_noncompleted_commit_still_publishes_discovery_without_training(
    tmp_path: Path, outcome: str,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    queued: list[int] = []
    runtime.bind_fast_ingress(lambda url_id: queued.append(url_id) is None)
    parent = _discovery(runtime, url_id=41, features=FeatureVector(link_features(31)))
    child = _discovery(runtime, url_id=42, features=FeatureVector(link_features(32)))
    runtime.submit_discovery(None, (parent.url_id,), (parent,), ())
    runtime.submit_discovery(
        41, (child.url_id,), (child,), (),
        PageRewardObservation(
            value=1.0, trust=1.0,
            source=PageRewardSource.HUMAN, authority_label_id=1,
            class_probabilities=(1.0, 0.0, 0.0),
        ),
        outcome=outcome,
    )
    assert queued == [41, 42]
    assert runtime.families.html_link_direct.update_counter == 0
    assert set(runtime._fast_tickets) == {42}
    runtime.close()


def test_duplicate_or_failed_ingress_drops_only_lossable_learning_facts(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    child = _discovery(runtime, url_id=41, features=FeatureVector(link_features(31)))
    runtime.bind_fast_ingress(lambda url_id: False)
    runtime.submit_discovery(None, (child.url_id,), (child,), ())
    assert runtime._fast_tickets == {}

    def fail_ingress(url_id: int) -> bool:
        raise OSError("frontier stopped")

    runtime.bind_fast_ingress(fail_ingress)
    runtime.submit_discovery(None, (child.url_id,), (child,), ())
    assert runtime._fast_tickets == {}
    assert runtime.status_snapshot()["error_kind"] == "OSError"
    runtime.close()


def test_ingress_can_dispatch_before_its_callback_returns_without_losing_evidence(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    worker_results: list[object] = []

    def ingress(url_id: int) -> bool:
        def complete() -> None:
            runtime.submit_discovery(
                url_id, (), (), (),
                PageRewardObservation(
                    value=0.8, trust=0.7,
                    source=PageRewardSource.HUMAN, authority_label_id=1,
                    class_probabilities=(0.8, 0.0, 0.2),
                ),
            )
            worker_results.append(True)
        worker = Thread(target=complete)
        worker.start()
        worker.join(timeout=1)
        assert not worker.is_alive()
        return True

    runtime.bind_fast_ingress(ingress)
    child = _discovery(runtime, url_id=41, features=FeatureVector(link_features(31)))
    runtime.submit_discovery(None, (child.url_id,), (child,), ())
    assert worker_results == [True]
    assert runtime._fast_tickets == {}
    assert runtime.families.html_link_direct.update_counter == 1
    runtime.close()


def test_invalid_page_does_not_block_independent_exact_e1_settlement(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    runtime.bind_fast_ingress(lambda url_id: True)
    features = FeatureVector(link_features(33))
    direct, expansion, discovery = runtime.predict_links_batch((features,))[0]
    child = _discovery(
        runtime, url_id=42, features=features,
        expansion_prediction=replace(expansion, trust=0.5),
    )
    runtime.submit_discovery(None, (child.url_id,), (child,), ())
    foreign = replace(
        runtime.predict_page(FeatureVector(page_features(33))),
        expected_value=0.4, trust=0.3, model_lineage="foreign-page-lineage",
    )
    exact = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=0, authoritative_children=(),
    )
    runtime.submit_discovery(
        42, (), (), (exact,),
        PageRewardObservation(
            value=0.4, trust=0.3, source=PageRewardSource.PAGE_MODEL,
            served_prediction=foreign,
            class_probabilities=(0.4, 0.0, 0.6),
        ),
    )
    assert runtime.families.html_link_direct.update_counter == 0
    assert runtime.families.html_link_one_hop_expansion.update_counter == 1
    assert runtime._fast_tickets == {}
    assert runtime.status_snapshot()["error_kind"] is not None
    runtime.close()


@pytest.mark.parametrize("summary_count", (1, 2))
def test_only_one_incomplete_helper_call_attaches_a_one_hop_parent_frame(
    tmp_path: Path, summary_count: int,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    runtime.bind_fast_ingress(lambda url_id: True)
    parent = _discovery(runtime, url_id=41, features=FeatureVector(link_features(31)))
    child = replace(
        _discovery(runtime, url_id=42, features=FeatureVector(link_features(32))),
        exact_after_selected=True,
        existing_exact_trust=1.0,
    )
    runtime.submit_discovery(None, (parent.url_id,), (parent,), ())
    incomplete = DiscoveryFeedbackSummary.from_authoritative_observations(
        eligible_child_count=1, authoritative_children=(),
    )
    runtime.submit_discovery(41, (child.url_id,), (child,), (incomplete,) * summary_count)
    runtime.submit_discovery(
        42, (), (), (),
        PageRewardObservation(
            value=0.8, trust=0.7,
            source=PageRewardSource.HUMAN, authority_label_id=1,
            class_probabilities=(0.8, 0.0, 0.2),
        ),
    )
    assert runtime.families.html_link_direct.update_counter == 1
    assert runtime.families.html_link_one_hop_expansion.update_counter == (
        1 if summary_count == 1 else 0
    )
    runtime.close()


def test_discard_and_shutdown_release_all_learning_evidence(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    runtime.bind_fast_ingress(lambda url_id: True)
    child = _discovery(runtime, url_id=41, features=FeatureVector(link_features(31)))
    runtime.submit_discovery(None, (child.url_id,), (child,), ())
    runtime.discard_fast(41)
    assert runtime._fast_tickets == {}
    runtime.submit_discovery(None, (child.url_id,), (child,), ())
    runtime.close()
    assert runtime._fast_tickets == {}


def test_private_page_observation_controls_direct_target_and_weight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(link_features(37))
    direct, expansion, discovery = runtime.predict_links_batch((features,))[0]
    ticket = FastFeedbackTicket(
        url_id=43,
        current_features=features.indices,
        direct_prediction=direct,
        expansion_prediction=expansion,
    )
    observed: list[tuple[tuple[float, float, float], float]] = []
    original = ModelFamily.update

    def observe_update(
        family: ModelFamily,
        indices: object,
        reward: tuple[float, float, float],
        *,
        sample_weight: float = 1.0,
        served_prediction: object = None,
        independent_label: bool = True,
    ) -> object:
        if family.name is ModelFamilyName.HTML_LINK_DIRECT:
            observed.append((reward, sample_weight))
        return original(
            family,
            indices,  # type: ignore[arg-type]
            reward,
            sample_weight=sample_weight,
            served_prediction=served_prediction,  # type: ignore[arg-type]
            independent_label=independent_label,
        )

    monkeypatch.setattr(ModelFamily, "update", observe_update)
    runtime._update_fast_ticket(
        ticket,
        outcome="completed",
        page_observation=PageRewardObservation(
            value=0.4,
            trust=0.3,
            source=PageRewardSource.LLM,
            authority_label_id=1,
            class_probabilities=(0.4, 0.0, 0.6),
        ),
    )

    assert observed == [((0.4, 0.0, 0.6), 0.3)]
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
        features=FeatureVector(link_features(53)),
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

    runtime._update_fast_ticket(
        ticket,
        outcome="completed",
        page_observation=PageRewardObservation(
            value=0.7,
            trust=0.6,
            source=PageRewardSource.HUMAN,
            authority_label_id=4,
            class_probabilities=(0.7, 0.0, 0.3),
        ),
    )

    families = runtime.families
    assert families is not None
    assert families.html_link_direct.update_counter == 0
    assert families.html_link_one_hop_expansion.update_counter == 1
    assert runtime.status_snapshot()["error_kind"] == (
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
        features=FeatureVector(link_features(54)),
    )

    def fail_expansion(_decision: OneHopSettlementDecision) -> bool:
        raise OSError("expansion head unavailable")

    monkeypatch.setattr(runtime, "record_expansion", fail_expansion)
    runtime._update_fast_ticket(
        ticket,
        outcome="completed",
        page_observation=PageRewardObservation(
            value=0.8,
            trust=0.7,
            source=PageRewardSource.LLM,
            authority_label_id=5,
            class_probabilities=(0.8, 0.0, 0.2),
        ),
    )

    families = runtime.families
    assert families is not None
    assert families.html_link_direct.update_counter == 1
    assert families.html_link_one_hop_expansion.update_counter == 0
    assert runtime.status_snapshot()["error_kind"] == "OSError"
    runtime.close()


def test_page_model_observation_must_match_the_page_family_contract(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(link_features(39))
    page_prediction = replace(
        runtime.predict_page(FeatureVector(page_features(39))),
        expected_value=0.6,
        trust=0.4,
    )
    direct, expansion, discovery = runtime.predict_links_batch((features,))[0]
    ticket = FastFeedbackTicket(
        url_id=47,
        current_features=features.indices,
        direct_prediction=direct,
        expansion_prediction=replace(expansion, trust=0.5),
    )
    foreign = replace(page_prediction, model_lineage="foreign-page-lineage")

    with pytest.raises(ValueError, match="incompatible"):
        runtime._update_fast_ticket(
            ticket,
            outcome="completed",
            page_observation=PageRewardObservation(
                value=float(foreign.expected_value),
                trust=foreign.trust,
                source=PageRewardSource.PAGE_MODEL,
                served_prediction=foreign,
                class_probabilities=(float(foreign.expected_value), 0.0, 1.0 - (float(foreign.expected_value))),
            ),
        )
    runtime.close()


def test_only_one_complete_helper_summary_can_be_exact_expansion_gold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(link_features(41))
    direct, expansion, discovery = runtime.predict_links_batch((features,))[0]
    ticket = FastFeedbackTicket(
        url_id=53,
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
    runtime._settle_source_summaries(
        ticket,
        outcome="completed",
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
    runtime._settle_source_summaries(
        ticket,
        outcome="completed",
        summaries=(first_call, second_call),
        summaries_complete=True,
    )
    runtime._settle_source_summaries(
        ticket,
        outcome="completed",
        summaries=(first_call,),
        summaries_complete=False,
    )
    assert decisions == []
    runtime.close()


def test_parent_frame_uses_known_children_for_exact_and_lower_settlement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    features = FeatureVector(link_features(43))
    direct, expansion, discovery = runtime.predict_links_batch((features,))[0]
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
            current_features=features.indices,
            direct_prediction=direct,
            expansion_prediction=expansion,
            parent_frame=OneHopParentFrame(
                parent_features=link_features(47),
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
        class_probabilities=(0.6, 0.0, 0.4),
    )
    runtime._update_fast_ticket(
        ticket(exact=True),
        outcome="completed",
        page_observation=observation,
    )
    exact_decision = decisions[-1]
    assert exact_decision.kind is OneHopSettlementKind.EXACT_UPDATE
    assert exact_decision.target_value == pytest.approx(_aggregate_for_policy(runtime, (0.99, 0.6, 0.98)))
    assert exact_decision.sample_weight == pytest.approx(0.5)

    decisions.clear()
    kind = runtime._settle_parent_expansion(
        ticket(exact=False).parent_frame, page_value=observation.value, page_value_trust=observation.trust,
    )
    assert kind is OneHopSettlementKind.LOWER_BOUND_TELEMETRY
    assert decisions == []  # telemetry never reaches the expansion head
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


def test_parent_target_uses_observations_only_and_partial_frames_never_train(tmp_path, monkeypatch) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    ticket = _ticket_with_exact_parent(runtime, features=FeatureVector(link_features(61)))
    frame = replace(
        ticket.parent_frame,
        grounded_child_values=(0.1,),
    )
    decisions = []
    monkeypatch.setattr(runtime, "record_expansion", lambda decision: decisions.append(decision) or True)
    kind = runtime._settle_parent_expansion(frame, page_value=0.2, page_value_trust=0.8)
    assert kind is OneHopSettlementKind.EXACT_UPDATE
    assert decisions[0].target_value == pytest.approx(_aggregate_for_policy(runtime, (0.1, 0.2)))
    decisions.clear()
    partial = replace(frame, exact_after_selected=False)
    assert runtime._settle_parent_expansion(partial, page_value=0.2, page_value_trust=0.8) is OneHopSettlementKind.NO_UPDATE
    assert decisions == []
    runtime.close()


def test_observed_page_soft_target_updates_both_heads_without_independent_evidence(tmp_path) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    ticket = _ticket_with_exact_parent(runtime, features=FeatureVector(link_features(63)))
    prediction = replace(
        runtime.predict_page(FeatureVector(page_features(63))),
        trust=0.8,
        expected_value=0.8,
        class_probabilities=(0.1, 0.7, 0.2),
        base_class_probabilities=(0.1, 0.7, 0.2),
    )
    observation = PageRewardObservation.from_page_prediction(prediction)
    assert observation is not None
    runtime._update_fast_ticket(ticket, outcome="completed", page_observation=observation)
    for family in (runtime.families.html_link_direct, runtime.families.html_link_one_hop_expansion):
        assert family.update_counter == family.calibration.soft_updates == 1
        assert family.calibration.independent_updates == 0
        assert family.calibration.report()["reward"]["count"] == 0
        assert family.predict(ticket.current_features).trust == 0.0
        for member in family.ensemble.members:
            for coordinate in member.coordinates:
                assert coordinate.independent_count == 0
                assert not coordinate.feature_observations
    runtime.close()


def test_retired_domain_coordinates_are_reclaimed_and_stale_samples_cannot_restore_them(tmp_path) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    term = "新专有名词"
    page_domain = encode_feature_key(family=PAGE_FEATURE_FAMILY, channel=PageFeatureChannel.DOMAIN_TERM, value=term)
    page_word = encode_feature_key(family=PAGE_FEATURE_FAMILY, channel=PageFeatureChannel.TEXT_TOKEN, value=term)
    link_domains = tuple(link_feature_index(channel, value) for channel, value in (
        (FeatureNamespace.ANCHOR, f"domain:{term}"),
        (FeatureNamespace.CONTEXT_LEFT, f"domain:{term}"),
        (FeatureNamespace.CONTEXT_RIGHT, f"domain:{term}"),
        (FeatureNamespace.CONTEXT, f"surrounding:domain:{term}"),
        (FeatureNamespace.CONTEXT, f"container:domain:{term}"),
        (FeatureNamespace.INTERACTION, f"region:main|domain:{term}"),
    ))
    link_word = link_feature_index(FeatureNamespace.ANCHOR, f"word:{term}")
    page = FeatureVector(tuple(sorted((page_domain, page_word))))
    link = FeatureVector(tuple(sorted((*link_domains, link_word))))
    runtime.record_page_label(page, (1.0, 0.0, 0.0))
    direct, expansion, discovery = runtime.predict_links_batch((link,))[0]
    runtime.record_link_direct(_direct_decision(direct, features=link.indices))
    decision = OneHopSettlementDecision(
        OneHopSettlementKind.EXACT_UPDATE, link.indices, target_value=0.8,
        sample_weight=1.0, served_prediction=expansion,
    )
    runtime.record_expansion(decision)
    from aichiver.db.enums import PageDiscoveryLabel
    discovery_ticket = FastFeedbackTicket(7, link.indices, direct, expansion, discovery_prediction=discovery)
    runtime.record_link_discovery(discovery_ticket, PageDiscoveryLabel.USEFUL)
    runtime.bind_stream_learning(observer=None, lexicon=SimpleNamespace(
        snapshot=lambda: KeywordMatcherSnapshot(version="empty"), flush=lambda: None,
    ))
    runtime.sync_lexicon_features((term,), ())
    for family in runtime.families.all():
        removed = {page_domain} if family.name is ModelFamilyName.PAGE_DIRECT else set(link_domains)
        assert not removed.intersection(family.ensemble.feature_order)
        restored = runtime.checkpoint_store.load_family(family.name)
        assert restored.ensemble.feature_order == family.ensemble.feature_order
    # All old in-flight feature vectors contain the retired term.
    runtime.record_page_label(page, (1.0, 0.0, 0.0))
    runtime.record_link_direct(_direct_decision(direct, features=link.indices))
    runtime.record_expansion(decision)
    runtime.record_link_discovery(discovery_ticket, PageDiscoveryLabel.USEFUL)
    for family in runtime.families.all():
        expected = page_word if family.name is ModelFamilyName.PAGE_DIRECT else link_word
        assert set(family.ensemble.feature_order) == {expected}
    runtime.close()


def test_automatic_checkpoint_is_per_family_and_close_does_not_rewrite_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        checkpoint_every_updates=2,
    )
    store = runtime.checkpoint_store
    assert store is not None
    features = FeatureVector(link_features(19))
    saved = _record_saves(monkeypatch)

    assert store.read_summary(ModelFamilyName.PAGE_DIRECT) is None
    assert store.read_summary(ModelFamilyName.HTML_LINK_DIRECT) is None

    direct = runtime.predict_links_batch((features,))[0][0]
    assert runtime.record_link_direct(
        _direct_decision(direct, features=features.indices)
    )
    assert runtime.record_link_direct(
        _direct_decision(direct, features=features.indices)
    )
    direct_summary = store.read_summary(ModelFamilyName.HTML_LINK_DIRECT)
    assert direct_summary is not None
    assert direct_summary.sample_count == 2
    assert saved == [ModelFamilyName.HTML_LINK_DIRECT]

    runtime.close()
    assert saved == [ModelFamilyName.HTML_LINK_DIRECT]
    assert store.read_summary(ModelFamilyName.PAGE_DIRECT) is None
    assert (
        store.read_summary(ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION)
        is None
    )


def _record_saves(monkeypatch: pytest.MonkeyPatch) -> list[ModelFamilyName]:
    saved: list[ModelFamilyName] = []
    original = FamilyCheckpointStore.save_family

    def recorded_save(store: FamilyCheckpointStore, family: ModelFamily) -> object:
        saved.append(family.name)
        return original(store, family)

    monkeypatch.setattr(FamilyCheckpointStore, "save_family", recorded_save)
    return saved


def test_checkpoint_failure_degrades_without_rolling_back_model_update(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        checkpoint_every_updates=1,
    )

    attempts: list[object] = []

    def fail_checkpoint(
        _store: FamilyCheckpointStore,
        family: object,
    ) -> object:
        attempts.append(family)
        raise OSError("checkpoint unavailable")

    monkeypatch.setattr(FamilyCheckpointStore, "save_family", fail_checkpoint)
    features = FeatureVector(link_features(23))
    direct = runtime.predict_links_batch((features,))[0][0]
    assert runtime.record_link_direct(
        _direct_decision(direct, features=features.indices)
    ) is True
    assert runtime.families.html_link_direct.update_counter == 1
    assert runtime.status_snapshot()["error_kind"] == "OSError"
    assert len(attempts) == 1
    runtime.close()
    assert runtime.status_snapshot()["state"] == "stopped"
    assert len(attempts) == 2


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
    saves = 0

    def observed_save(
        store: FamilyCheckpointStore,
        family: object,
    ) -> object:
        nonlocal active_writers, maximum_writers, saves
        with guard:
            active_writers += 1
            maximum_writers = max(maximum_writers, active_writers)
            saves += 1
        try:
            time.sleep(0.002)
            return original(store, family)  # type: ignore[arg-type]
        finally:
            with guard:
                active_writers -= 1

    monkeypatch.setattr(FamilyCheckpointStore, "save_family", observed_save)

    def update(index: int) -> bool:
        features = FeatureVector(link_features(100 + index))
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

    summary = runtime.checkpoint_store.read_summary(  # type: ignore[union-attr]
        ModelFamilyName.HTML_LINK_DIRECT
    )
    assert summary is not None
    assert summary.sample_count == 12
    assert saves == 12
    assert maximum_writers == 1
    runtime.close()


def test_prediction_deadline_survives_checkpoint_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        checkpoint_every_updates=1,
    )
    features = FeatureVector(link_features(211))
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
            FeatureVector(page_features(211)),
            deadline=started + 0.02,
        )
        assert page == LearningPrediction.unavailable()
        assert time.monotonic() - started < 0.15

        started = time.monotonic()
        status = runtime.status_lineage(deadline=started + 0.02)
        assert status.families == ()
        assert status.decision_policy is None
        assert time.monotonic() - started < 0.15

    finally:
        release_checkpoint.set()
        writer.join(timeout=2)
        runtime.close()

    assert not writer.is_alive()
    assert writer_outcome == [True]


def test_concurrent_close_is_idempotent_and_checkpoints_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _runtime(
        tmp_path,
        LearningMode.TRAINING,
        checkpoint_every_updates=100,
    )
    saved = _record_saves(monkeypatch)
    features = FeatureVector(link_features(29))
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

    assert saved == [ModelFamilyName.HTML_LINK_DIRECT]
    assert runtime.checkpoint_store.read_summary(  # type: ignore[union-attr]
        ModelFamilyName.HTML_LINK_DIRECT
    ) is not None
    assert runtime.status_snapshot()["state"] == "stopped"
    with pytest.raises(RuntimeError, match="closed"):
        runtime.predict_page(FeatureVector(()))


def test_status_reads_stream_aggregates_without_holding_the_model_lock(tmp_path) -> None:
    runtime = _runtime(tmp_path, LearningMode.TRAINING)
    with ThreadPoolExecutor(max_workers=1) as pool:
        def sampling_status():
            prediction = pool.submit(runtime.predict_page, FeatureVector(page_features(11))).result(timeout=1)
            return {"model_available": prediction.available}

        lexicon_status = {"candidate_count": 4, "base_related_brier": 0.2, "fused_related_brier": 0.15}
        runtime.bind_stream_learning(
            observer=None, status=sampling_status,
            lexicon=SimpleNamespace(
                status_snapshot=lambda: lexicon_status,
                fuse_terms=lambda p, terms: SimpleNamespace(probabilities=p, lexical_score=0.0, fusion_weight=0.0),
                flush=lambda: None,
            ),
        )
        snapshot = runtime.status_snapshot()
        assert snapshot["sampling"] == {"model_available": True}
        assert snapshot["lexicon"] == lexicon_status
    runtime.close()
