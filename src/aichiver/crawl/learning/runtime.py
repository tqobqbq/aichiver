"""Coordinator-owned learning models, prediction RPC, and checkpoints.

This is the only production composition allowed to own mutable model state.
Resident package Cells use a read-only prediction surface and publish discovery
observations after a known package transaction COMMIT.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from threading import RLock
import time

from site_package_sdk import (
    FeatureVector,
    LearningDecisionPolicy,
    LearningFamilyLineage,
    LearningLineageSnapshot,
    LearningPrediction,
)

from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.discovery.policy import (
    LearningMode,
    PolicyError,
    TopicLearningPolicy,
    load_topic_learning_policy,
)
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import (
    CALIBRATION_CONTRACT,
    FamilyPrediction,
    ModelFamilies,
    ModelFamily,
    ModelFamilyName,
    create_model_family,
)
from aichiver.link_value import aggregate_one_hop, correct_one_hop_values
from aichiver.crawl.learning.discovery_feedback import (
    MAX_DISCOVERY_ELIGIBLE_CHILDREN,
    DiscoveryFeedbackSummary,
    DiscoverySummaryKind,
    SelectedDiscoveryFeedback,
)
from aichiver.crawl.frontier.fast_feedback import (
    DirectUpdateDecision,
    FastFeedbackTicket,
    OneHopParentFrame,
    OneHopSettlementDecision,
    OneHopSettlementKind,
    decide_immediate_exact_one_hop,
    decide_parent_frame_one_hop,
)
from aichiver.page_reward import (
    PageRewardObservation,
    PageRewardSource,
)


MAX_SERVED_UPDATE_STALENESS = 4_096


@dataclass(frozen=True, slots=True)
class PageDirectRebuildSample:
    """One authoritative immutable page X/Y fact for a fresh rebuild."""

    label_id: int
    url_id: int
    features: FeatureVector
    target: float
    sample_weight: float


class CoordinatorLearningRuntime:
    """Serialized owner of all three online model families.

    A valid ``disabled`` policy deliberately leaves ``families``, checkpoint
    storage unconstructed.  A malformed/unreadable policy
    uses the same safe behavior while retaining a bounded degraded status.
    """

    def __init__(
        self,
        *,
        policy: TopicLearningPolicy | None,
        checkpoint_store: FamilyCheckpointStore | None,
        families: ModelFamilies | None,
        checkpoint_every_updates: int,
        keyword_matcher_snapshot: Callable[[], KeywordMatcherSnapshot] | None = None,
        policy_failure: BaseException | None = None,
    ) -> None:
        self.policy = policy
        self.checkpoint_store = checkpoint_store
        self.families = families
        self.checkpoint_every_updates = checkpoint_every_updates
        self._failure = policy_failure
        self._keyword_matcher_snapshot = keyword_matcher_snapshot
        self._fast_ingress: Callable[[int], bool] | None = None
        self._fast_tickets: dict[int, FastFeedbackTicket] = {}
        self._lock = RLock()
        self._closed = False
        self._checkpoint_counters = {
            family.name: family.update_counter
            for family in (() if families is None else families.all())
        }

    @property
    def mode(self) -> LearningMode:
        policy = self.policy
        return LearningMode.DISABLED if policy is None else policy.mode

    @property
    def enabled(self) -> bool:
        return self.families is not None

    def predict_page(
        self,
        features: FeatureVector,
        *,
        deadline: float | None = None,
    ) -> LearningPrediction:
        if not _acquire_before(self._lock, deadline):
            return LearningPrediction.unavailable()
        try:
            self._require_open()
            families = self.families
            if families is None or not self.mode.predicts:
                return LearningPrediction.unavailable()
            return _public_prediction(families.page_direct.predict(features.indices))
        finally:
            self._lock.release()

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
        *,
        deadline: float | None = None,
    ) -> tuple[tuple[LearningPrediction, LearningPrediction], ...]:
        # Prediction cost is bounded per call; larger batches go unpredicted.
        if len(features) > MAX_DISCOVERY_ELIGIBLE_CHILDREN or not _acquire_before(self._lock, deadline):
            return _unavailable_link_batch(len(features))
        try:
            self._require_open()
            families = self.families
            if families is None or not self.mode.predicts:
                return _unavailable_link_batch(len(features))
            direct = families.html_link_direct
            expansion = families.html_link_one_hop_expansion
            return tuple(
                (_public_prediction(direct.predict(item.indices)), _public_prediction(expansion.predict(item.indices)))
                for item in features
            )
        finally:
            self._lock.release()

    def status_lineage(
        self,
        *,
        deadline: float | None = None,
    ) -> LearningLineageSnapshot:
        if not _acquire_before(self._lock, deadline):
            return LearningLineageSnapshot()
        try:
            self._require_open()
            policy = self.policy
            families = self.families
            return LearningLineageSnapshot(
                families=() if families is None else tuple(_family_lineage(family) for family in families.all()),
                decision_policy=None if policy is None else _decision_policy(policy),
                keyword_matcher=self._matcher_snapshot(),
            )
        finally:
            self._lock.release()

    def bind_fast_ingress(self, ingress: Callable[[int], bool]) -> None:
        """Connect committed discoveries to the coordinator's single URL queue."""

        with self._lock:
            self._require_open()
            self._fast_ingress = ingress

    def discard_fast(self, url_id: int) -> None:
        """Forget lossable learning facts when queued execution is cancelled."""

        with self._lock:
            self._fast_tickets.pop(url_id, None)

    def clear_fast(self) -> None:
        with self._lock:
            self._fast_tickets.clear()

    def submit_discovery(
        self,
        source_url_id: int | None,
        fast_url_ids: tuple[int, ...],
        feedbacks: tuple[SelectedDiscoveryFeedback, ...],
        summaries: tuple[DiscoveryFeedbackSummary, ...],
        page_reward_observation: PageRewardObservation | None = None,
        summaries_complete: bool = True,
        *,
        outcome: str = "completed",
    ) -> None:
        """Consume known-COMMIT observations and prepend selected child URLs.

        The only retained fast state is learning evidence keyed by URL. Queue
        admission is called outside the model lock, so scheduling never waits
        for this lock while its callback waits for the frontier lock.
        """

        with self._lock:
            self._require_open()
            parent = self._fast_tickets.pop(source_url_id, None)
            if self.mode.updates and parent is not None:
                try:
                    self._update_fast_ticket(
                        parent,
                        outcome=outcome,
                        page_observation=page_reward_observation,
                    )
                except Exception as failure:
                    self._degrade(failure)
                try:
                    self._settle_source_summaries(
                        parent,
                        outcome=outcome,
                        summaries=summaries,
                        summaries_complete=summaries_complete,
                    )
                except Exception as failure:
                    self._degrade(failure)
            attach_parent = (
                outcome == "completed"
                and summaries_complete
                and len(summaries) == 1
                and len(feedbacks) == 1
                and summaries[0].kind is not DiscoverySummaryKind.EXACT
            )
            ingress = self._fast_ingress
            tickets = {
                feedback.url_id: self._discovery_ticket(
                    feedback,
                    parent_ticket=parent if attach_parent else None,
                )
                for feedback in feedbacks
            } if self.mode.updates and ingress is not None else {}

        if ingress is None:
            return
        for url_id in dict.fromkeys(fast_url_ids):
            ticket = tickets.get(url_id)
            with self._lock:
                if self._closed or url_id in self._fast_tickets:
                    continue
                if ticket is not None:
                    self._fast_tickets[url_id] = ticket
            accepted = False
            try:
                accepted = ingress(url_id)
            except Exception as failure:
                with self._lock:
                    self._degrade(failure)
            finally:
                if not accepted and ticket is not None:
                    with self._lock:
                        if self._fast_tickets.get(url_id) is ticket:
                            self._fast_tickets.pop(url_id)

    def _settle_source_summaries(
        self,
        ticket: FastFeedbackTicket,
        *,
        outcome: str,
        summaries: tuple[DiscoveryFeedbackSummary, ...],
        summaries_complete: bool,
    ) -> None:
        """Train E1 only from one complete exact summary; helper calls never merge."""

        policy = self.policy
        if (
            outcome != "completed"
            or policy is None
            or not summaries_complete
            or len(summaries) != 1
            or summaries[0].kind is not DiscoverySummaryKind.EXACT
            or not ticket.expansion_prediction.available
        ):
            return
        summary = summaries[0]
        exact_value = aggregate_one_hop(
            summary.authoritative_child_values,
            top_k=policy.value.aggregate_top_k,
            power=policy.value.aggregate_power,
            saturation=policy.value.aggregate_saturation,
        )
        self.record_expansion(
            decide_immediate_exact_one_hop(ticket, exact_value=exact_value, label_trust=summary.label_trust)
        )

    def _update_fast_ticket(
        self,
        ticket: FastFeedbackTicket,
        *,
        outcome: str,
        page_observation: PageRewardObservation | None,
    ) -> None:
        observation = page_observation
        if outcome != "completed" or observation is None or observation.trust == 0.0:
            return
        self._validate_page_observation(observation)
        self._record_ticket_direct(ticket, observation)
        if ticket.parent_frame is not None:
            self._settle_parent_expansion(
                ticket.parent_frame,
                page_value=observation.value,
                page_value_trust=observation.trust,
            )

    def _record_ticket_direct(
        self,
        ticket: FastFeedbackTicket,
        observation: PageRewardObservation,
    ) -> bool:
        """Attempt the direct head without owning expansion control flow."""

        try:
            if not self.record_link_direct(DirectUpdateDecision(
                ticket.current_features, observation.value, observation.trust, ticket.direct_prediction,
            )):
                raise RuntimeError("direct head rejected a valid page-D sample")
        except Exception as failure:
            self._degrade(failure)
            return False
        return True

    def _settle_parent_expansion(
        self,
        frame: OneHopParentFrame,
        *,
        page_value: float,
        page_value_trust: float,
    ) -> OneHopSettlementKind | None:
        """Attempt the parent head independently from the direct head."""

        value_policy = self.policy.value
        try:
            corrected = correct_one_hop_values(frame.frozen_child_values, frame.selected_index, page_value)
            corrected_aggregate = aggregate_one_hop(
                corrected,
                top_k=value_policy.aggregate_top_k,
                power=value_policy.aggregate_power,
                saturation=value_policy.aggregate_saturation,
            )
            grounded_lower_bound = aggregate_one_hop(
                (*frame.grounded_child_values, page_value),
                top_k=value_policy.aggregate_top_k,
                power=value_policy.aggregate_power,
                saturation=value_policy.aggregate_saturation,
            )
            expansion = decide_parent_frame_one_hop(
                frame,
                child_page_value_trust=page_value_trust,
                corrected_aggregate=corrected_aggregate,
                lower_bound_saturated=grounded_lower_bound >= value_policy.lower_bound_expansion_floor,
                weak_expansion_scale=value_policy.weak_expansion_scale,
                weak_expansion_min_weight=value_policy.weak_expansion_min_weight,
            )
            if expansion.updates_model and not self.record_expansion(expansion):
                raise RuntimeError("expansion head rejected a valid parent sample")
        except Exception as failure:
            self._degrade(failure)
            return None
        return expansion.kind

    def _discovery_ticket(
        self,
        discovery: SelectedDiscoveryFeedback,
        *,
        parent_ticket: FastFeedbackTicket | None,
    ) -> FastFeedbackTicket:
        parent_frame = None
        if parent_ticket is not None and parent_ticket.expansion_prediction.available:
            # Only the parent's current edge enters the frame, so no ancestor propagates.
            parent_frame = OneHopParentFrame(
                parent_features=parent_ticket.current_features,
                frozen_child_values=discovery.frozen_child_values,
                selected_index=discovery.selected_frozen_index,
                selected_was_prediction_top1=discovery.selected_was_prediction_top1,
                top_dominance=discovery.top_dominance,
                served_expansion_prediction=parent_ticket.expansion_prediction,
                exact_after_selected=discovery.exact_after_selected,
                existing_exact_trust=discovery.existing_exact_trust,
                grounded_child_values=discovery.grounded_child_values,
            )
        return FastFeedbackTicket(
            url_id=discovery.url_id,
            current_features=discovery.features.indices,
            direct_prediction=discovery.direct_prediction,
            expansion_prediction=discovery.expansion_prediction,
            parent_frame=parent_frame,
        )

    def review_page_prediction(
        self,
        features: FeatureVector,
    ) -> FamilyPrediction | None:
        """Page-direct prediction shown to reviewers; ``None`` until trained."""

        with self._lock:
            families = self.families
            if self._closed or families is None or families.page_direct.update_counter == 0:
                return None
            return families.page_direct.predict(features.indices)

    def rebuild_page_family(
        self,
        sample_source: Callable[[], Iterable[PageDirectRebuildSample]],
    ) -> bool:
        """Delete durable page-D, rebuild from authority, then publish."""

        with self._lock:
            self._require_open()
            families = self.families
            store = self.checkpoint_store
            if families is None or store is None:
                return False
            store.delete_family(ModelFamilyName.PAGE_DIRECT)
            rebuilt = create_model_family(ModelFamilyName.PAGE_DIRECT)
            for sample in sample_source():
                rebuilt.update(
                    sample.features.indices,
                    sample.target,
                    sample_weight=sample.sample_weight,
                    served_prediction=rebuilt.predict(sample.features.indices),
                )
            if rebuilt.update_counter:
                try:
                    store.save_family(rebuilt)
                except Exception as failure:
                    self._degrade(failure)
                    return False
            families.page_direct = rebuilt
            self._checkpoint_counters[ModelFamilyName.PAGE_DIRECT] = rebuilt.update_counter
            return True

    def record_link_direct(self, decision: DirectUpdateDecision) -> bool:
        with self._lock:
            family = self._updating_family(ModelFamilyName.HTML_LINK_DIRECT)
            if family is None:
                return False
            served = self._served_prediction(
                family,
                features=decision.features,
                prediction=decision.served_prediction,
            )
            previous = family.update_counter
            family.update(
                decision.features,
                decision.target_value,
                sample_weight=decision.sample_weight,
                served_prediction=served,
            )
            if family.update_counter == previous:
                return False
            self._checkpoint_if_due(family)
            return True

    def record_expansion(
        self,
        decision: OneHopSettlementDecision,
    ) -> bool:
        with self._lock:
            self._require_open()
            if not decision.updates_model:
                return False
            family = self._updating_family(ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION)
            if family is None:
                return False
            served = self._served_prediction(
                family, features=decision.features, prediction=decision.served_prediction,
            )
            previous = family.update_counter
            family.update(
                decision.features,
                decision.target_value,
                sample_weight=decision.sample_weight,
                served_prediction=served,
            )
            if family.update_counter == previous:
                return False
            self._checkpoint_if_due(family)
            return True

    def status_snapshot(self) -> dict[str, object]:
        with self._lock:
            failure = self._failure
            return {
                "state": "stopped" if self._closed else "ready",
                "mode": self.mode.value,
                "error_kind": None if failure is None else type(failure).__name__,
            }

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._fast_tickets.clear()
            self._fast_ingress = None
            self._checkpoint_dirty()
            self._closed = True

    def _updating_family(
        self,
        name: ModelFamilyName,
    ) -> ModelFamily | None:
        self._require_open()
        families = self.families
        if families is None or not self.mode.updates:
            return None
        return families.get(name)

    def _served_prediction(
        self,
        family: ModelFamily,
        *,
        features: Iterable[int],
        prediction: LearningPrediction,
    ) -> FamilyPrediction:
        self._validate_prediction_contract(family, prediction)
        return replace(
            family.predict(tuple(features)),
            mean_expected_value=prediction.expected_value,
            model_confidence=prediction.model_confidence,
            trust=prediction.trust,
            lineage=prediction.model_lineage,
            feature_schema_version=prediction.feature_schema_version,
            calibration_contract=prediction.calibration_contract,
            served_update_counter=prediction.served_update_counter,
        )

    def _validate_page_observation(
        self,
        observation: PageRewardObservation,
    ) -> None:
        if observation.source is PageRewardSource.PAGE_MODEL:
            self._validate_prediction_contract(self.families.page_direct, observation.served_prediction)

    @staticmethod
    def _validate_prediction_contract(family: ModelFamily, prediction: LearningPrediction) -> None:
        """A served prediction trains only the model generation that served it."""
        current = family.update_counter
        if not 0 <= current - prediction.served_update_counter <= MAX_SERVED_UPDATE_STALENESS:
            raise ValueError("served prediction is outside the staleness bound")
        family_prediction = family.predict(())
        if (
            prediction.model_lineage != family_prediction.lineage
            or prediction.feature_schema_version != family_prediction.feature_schema_version
            or prediction.calibration_contract != family_prediction.calibration_contract
        ):
            raise ValueError("served prediction is incompatible with this family")

    def _checkpoint_if_due(self, family: ModelFamily) -> None:
        baseline = self._checkpoint_counters[family.name]
        if family.update_counter - baseline < self.checkpoint_every_updates:
            return
        self._save_family(family)

    def _checkpoint_dirty(self) -> None:
        store = self.checkpoint_store
        families = self.families
        if store is None or families is None:
            return
        for family in families.all():
            if family.update_counter == self._checkpoint_counters[family.name]:
                continue
            self._save_family(family)

    def _save_family(self, family: ModelFamily) -> None:
        store = self.checkpoint_store
        if store is None:
            self._degrade(RuntimeError("enabled learning lost its checkpoint store"))
            return
        try:
            store.save_family(family)
        except Exception as failure:
            # Model feedback follows a known root COMMIT.  Durable checkpoint
            # failure degrades learning but must never turn that operation into
            # an apparent rollback or negative sample.
            self._degrade(failure)
        else:
            self._checkpoint_counters[family.name] = family.update_counter

    def _degrade(self, failure: BaseException) -> None:
        self._failure = failure

    def _matcher_snapshot(self) -> KeywordMatcherSnapshot | None:
        snapshot = self._keyword_matcher_snapshot
        if snapshot is None:
            return None
        try:
            return snapshot()
        except Exception as failure:
            self._degrade(failure)
            return None

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("coordinator learning runtime is closed")


def build_coordinator_learning_runtime(
    *,
    checkpoint_dir: str | Path,
    checkpoint_every_updates: int,
    page_rebuild_samples: Callable[[], Iterable[PageDirectRebuildSample]],
    policy_path: str | Path | None = None,
    keyword_matcher_snapshot: Callable[[], KeywordMatcherSnapshot] | None = None,
) -> CoordinatorLearningRuntime:
    """Load link checkpoints and rebuild page-direct from authoritative X/Y."""

    try:
        policy = load_topic_learning_policy(policy_path)
    except (PolicyError, OSError, UnicodeError) as failure:
        return CoordinatorLearningRuntime(
            policy=None,
            checkpoint_store=None,
            families=None,
            checkpoint_every_updates=checkpoint_every_updates,
            keyword_matcher_snapshot=keyword_matcher_snapshot,
            policy_failure=failure,
        )
    if policy.mode is LearningMode.DISABLED:
        return CoordinatorLearningRuntime(
            policy=policy,
            checkpoint_store=None,
            families=None,
            checkpoint_every_updates=checkpoint_every_updates,
            keyword_matcher_snapshot=keyword_matcher_snapshot,
        )
    store = FamilyCheckpointStore(Path(checkpoint_dir))
    runtime = CoordinatorLearningRuntime(
        policy=policy,
        checkpoint_store=store,
        families=ModelFamilies(
            page_direct=create_model_family(ModelFamilyName.PAGE_DIRECT),
            html_link_direct=store.load_family(
                ModelFamilyName.HTML_LINK_DIRECT
            ),
            html_link_one_hop_expansion=store.load_family(
                ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION
            ),
        ),
        checkpoint_every_updates=checkpoint_every_updates,
        keyword_matcher_snapshot=keyword_matcher_snapshot,
    )
    try:
        runtime.rebuild_page_family(page_rebuild_samples)
    except Exception as failure:
        runtime._degrade(failure)
    return runtime


def _decision_policy(policy: TopicLearningPolicy) -> LearningDecisionPolicy:
    return LearningDecisionPolicy(
        mode=policy.mode.value,
        aggregate_top_k=policy.value.aggregate_top_k,
        aggregate_power=policy.value.aggregate_power,
        admission_threshold=policy.admission.threshold,
        admission_floor=policy.admission.floor,
        cold_exploration=policy.admission.cold_exploration,
        mature_exploration=policy.admission.mature_exploration,
        uniform_exploration_probability=(
            policy.fast_feedback.uniform_exploration_probability
        ),
        fast_feedback_probability=policy.fast_feedback.fast_feedback_probability,
    )


def _public_prediction(prediction: FamilyPrediction) -> LearningPrediction:
    return LearningPrediction(
        expected_value=prediction.mean_expected_value,
        model_confidence=prediction.model_confidence,
        trust=prediction.trust,
        model_lineage=prediction.lineage,
        feature_schema_version=prediction.feature_schema_version,
        calibration_contract=prediction.calibration_contract,
        served_update_counter=prediction.served_update_counter,
    )


def _acquire_before(lock: RLock, deadline: float | None) -> bool:
    if deadline is None:
        return lock.acquire()
    remaining = deadline - time.monotonic()
    return remaining > 0.0 and lock.acquire(timeout=remaining)


def _unavailable_link_batch(
    count: int,
) -> tuple[tuple[LearningPrediction, LearningPrediction], ...]:
    unavailable = LearningPrediction.unavailable
    return tuple((unavailable(), unavailable()) for _index in range(count))


def _family_lineage(family: ModelFamily) -> LearningFamilyLineage:
    with family.serialization_guard():
        return LearningFamilyLineage(
            family=family.name.value,
            model_lineage=family.lineage,
            feature_schema_version=family.ensemble.feature_schema.version,
            calibration_contract=CALIBRATION_CONTRACT,
            served_update_counter=family.ensemble.sample_count,
        )


__all__ = [
    "MAX_SERVED_UPDATE_STALENESS",
    "CoordinatorLearningRuntime",
    "PageDirectRebuildSample",
    "build_coordinator_learning_runtime",
]
