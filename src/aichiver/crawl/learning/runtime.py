"""Coordinator-owned learning models, prediction RPC, and checkpoints.

This is the only production composition allowed to own mutable model state.
Resident package Cells use a read-only prediction surface and publish discovery
observations after a known package transaction COMMIT.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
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
from aichiver.db.enums import PageDiscoveryLabel
from aichiver.learning.discovery.features import FeatureNamespace
from aichiver.learning.feature_keys import (
    HTML_LINK_FEATURE_FAMILY,
    PAGE_FEATURE_FAMILY,
    decode_feature_key,
)
from aichiver.learning.topic.features import PageFeatureChannel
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
    ServedPrediction,
    ModelFamilies,
    ModelFamily,
    ModelFamilyName,
    create_model_family,
)
from aichiver.link_value import aggregate_one_hop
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
MAX_FAST_TICKETS = 4_096


class CoordinatorLearningRuntime:
    """Serialized owner of all independent online model families.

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
        self._fast_observer = None
        self._stream_status = None
        self._lexicon = None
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
            prediction = _public_prediction(families.page_direct.predict(features.indices))
            if self._lexicon is not None:
                fusion = self._lexicon.fuse_terms(prediction.class_probabilities, _lexical_terms(features))
                prediction = replace(
                    prediction, expected_value=sum(fusion.probabilities[:2]),
                    base_class_probabilities=prediction.class_probabilities,
                    class_probabilities=fusion.probabilities,
                    lexical_score=fusion.lexical_score, fusion_weight=fusion.fusion_weight,
                )
            return prediction
        finally:
            self._lock.release()

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
        *,
        deadline: float | None = None,
    ) -> tuple[tuple[LearningPrediction, LearningPrediction, LearningPrediction], ...]:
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
            discovery = families.html_link_discovery
            return tuple(
                (_public_prediction(direct.predict(item.indices)), _public_prediction(expansion.predict(item.indices)),
                 _public_prediction(discovery.predict(item.indices)))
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
        source_capture_id: int | None = None,
        source_page_features: object | None = None,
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
                    if self._fast_observer is None:
                        self._update_fast_ticket(
                            parent, outcome=outcome, page_observation=page_reward_observation,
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

        if self.mode.updates and parent is not None and self._fast_observer is not None and outcome == "completed":
            try:
                self._fast_observer(parent, page_reward_observation, source_capture_id, source_page_features)
            except Exception as failure:
                with self._lock:
                    self._degrade(failure)
        if ingress is None:
            return
        for url_id in dict.fromkeys(fast_url_ids):
            ticket = tickets.get(url_id)
            with self._lock:
                if self._closed or url_id in self._fast_tickets:
                    continue
                if ticket is not None and len(self._fast_tickets) < MAX_FAST_TICKETS:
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
                independent_label=observation.authoritative,
            )

    def _record_ticket_direct(
        self,
        ticket: FastFeedbackTicket,
        observation: PageRewardObservation,
    ) -> bool:
        """Attempt the direct head without owning expansion control flow."""

        if observation.class_probabilities is None:
            return False
        try:
            if not self.record_link_direct(DirectUpdateDecision(
                ticket.current_features, observation.class_probabilities,
                observation.trust * (1.0 if observation.authoritative else 0.1),
                ticket.direct_prediction, observation.authoritative,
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
        independent_label: bool = True,
    ) -> OneHopSettlementKind | None:
        """Attempt the parent head independently from the direct head."""

        value_policy = self.policy.value
        try:
            observed_aggregate = aggregate_one_hop(
                (*frame.grounded_child_values, page_value),
                top_k=value_policy.aggregate_top_k,
                power=value_policy.aggregate_power,
                saturation=value_policy.aggregate_saturation,
            )
            expansion = decide_parent_frame_one_hop(
                frame,
                child_page_value_trust=page_value_trust,
                observed_aggregate=observed_aggregate,
                lower_bound_saturated=observed_aggregate >= value_policy.lower_bound_expansion_floor,
                weak_expansion_scale=value_policy.weak_expansion_scale,
                weak_expansion_min_weight=value_policy.weak_expansion_min_weight,
                independent_label=independent_label,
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
            discovery_prediction=discovery.discovery_prediction,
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

    def bind_stream_learning(self, *, observer, lexicon, status=None) -> None:
        self._fast_observer = observer
        self._lexicon = lexicon
        self._stream_status = status

    def page_feature_novelty(self, features: FeatureVector) -> float:
        with self._lock:
            if self.families is None or not features.indices:
                return 0.0
            known = self.families.page_direct.ensemble.feature_order
            return sum(index not in known for index in features.indices) / len(features.indices)

    def sync_lexicon_features(
        self, previous_terms: Iterable[str], current_terms: Iterable[str],
    ) -> None:
        """Reclaim retired neutral domain coordinates from every model head."""

        retired = set(previous_terms).difference(current_terms)
        if not retired:
            return
        with self._lock:
            self._require_open()
            if self.families is None:
                return
            for family in self.families.all():
                discarded = tuple(
                    index for index in family.ensemble.feature_order
                    if _domain_feature_term(index) in retired
                )
                if not discarded:
                    continue
                family.discard_features(discarded)
                # Eviction changes state without advancing the sample counter.
                # Mark it dirty before saving so a failed save retries at close.
                self._checkpoint_counters[family.name] = -1
                self._save_family(family)

    def _current_features(self, indices: tuple[int, ...]) -> tuple[int, ...]:
        """Prevent in-flight samples from resurrecting a retired domain term."""

        if self._lexicon is None:
            return indices
        active = set(self._lexicon.snapshot().domain_terms)
        return tuple(
            index for index in indices
            if (term := _domain_feature_term(index)) is None or term in active
        )

    def record_page_label(self, features, probabilities, *, weight=1.0, prediction=None) -> bool:
        """Consume one independent label; no replay or historical feature store."""
        with self._lock:
            family = self._updating_family(ModelFamilyName.PAGE_DIRECT)
            if family is None:
                return False
            served = None if prediction is None else self._served_prediction(family, prediction=prediction)
            family.update(self._current_features(features.indices), probabilities, sample_weight=weight,
                          served_prediction=served, independent_label=True)
            self._checkpoint_if_due(family)
            return True

    def record_link_discovery(self, ticket: FastFeedbackTicket, label: PageDiscoveryLabel) -> bool:
        """Teach navigation usefulness independently of realized one-hop yield."""
        if label is PageDiscoveryLabel.UNKNOWN or not ticket.discovery_prediction.available:
            return False
        with self._lock:
            family = self._updating_family(ModelFamilyName.HTML_LINK_DISCOVERY)
            if family is None:
                return False
            served = self._served_prediction(family, prediction=ticket.discovery_prediction)
            family.update(
                self._current_features(ticket.current_features),
                float(label is PageDiscoveryLabel.USEFUL),
                served_prediction=served, independent_label=True,
            )
            self._checkpoint_if_due(family)
            return True

    def finish_fast_observation(self, ticket, observation) -> None:
        with self._lock:
            if self._closed or not self.mode.updates:
                return
            self._update_fast_ticket(ticket, outcome="completed", page_observation=observation)

    def record_link_direct(self, decision: DirectUpdateDecision) -> bool:
        with self._lock:
            family = self._updating_family(ModelFamilyName.HTML_LINK_DIRECT)
            if family is None:
                return False
            served = self._served_prediction(
                family,
                prediction=decision.served_prediction,
            )
            previous = family.update_counter
            family.update(
                self._current_features(decision.features),
                decision.target_value,
                sample_weight=decision.sample_weight,
                served_prediction=served,
                independent_label=decision.independent_label,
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
                family, prediction=decision.served_prediction,
            )
            previous = family.update_counter
            family.update(
                self._current_features(decision.features),
                decision.target_value,
                sample_weight=decision.sample_weight,
                served_prediction=served,
                independent_label=decision.independent_label,
            )
            if family.update_counter == previous:
                return False
            self._checkpoint_if_due(family)
            return True

    def status_snapshot(self) -> dict[str, object]:
        with self._lock:
            failure = self._failure
            status = {
                "state": "stopped" if self._closed else "ready",
                "mode": self.mode.value,
                "error_kind": None if failure is None else type(failure).__name__,
                "families": [] if self.families is None else [
                    _family_status(family) for family in self.families.all()
                ],
                "pending_fast_tickets": len(self._fast_tickets),
                "pending_fast_ticket_limit": MAX_FAST_TICKETS,
            }
            stream_status, lexicon = self._stream_status, self._lexicon
        # Streaming updates lock stream -> model. Never call back into that
        # stream while holding the model lock in the opposite order.
        status["sampling"] = None if stream_status is None else stream_status()
        status["lexicon"] = None if lexicon is None else lexicon.status_snapshot()
        return status

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._fast_tickets.clear()
            self._fast_ingress = None
            self._checkpoint_dirty()
            if self._lexicon is not None:
                self._lexicon.flush()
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
        prediction: LearningPrediction,
    ) -> ServedPrediction:
        self._validate_prediction_contract(family, prediction)
        probabilities = prediction.base_class_probabilities or prediction.class_probabilities
        return ServedPrediction(
            family=family.name,
            mean_expected_value=(
                sum(probabilities[:2]) if probabilities is not None else prediction.expected_value
            ),
            model_confidence=prediction.model_confidence,
            lineage=prediction.model_lineage,
            feature_schema_version=prediction.feature_schema_version,
            calibration_contract=prediction.calibration_contract,
            served_update_counter=prediction.served_update_counter,
            class_probabilities=probabilities,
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
        if (
            prediction.model_lineage != family.lineage
            or prediction.feature_schema_version != family.ensemble.feature_schema.version
            or prediction.calibration_contract != CALIBRATION_CONTRACT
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
    policy_path: str | Path | None = None,
    keyword_matcher_snapshot: Callable[[], KeywordMatcherSnapshot] | None = None,
) -> CoordinatorLearningRuntime:
    """Restore current streaming state; never replay historical samples."""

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
            page_direct=store.load_family(ModelFamilyName.PAGE_DIRECT),
            html_link_direct=store.load_family(
                ModelFamilyName.HTML_LINK_DIRECT
            ),
            html_link_one_hop_expansion=store.load_family(
                ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION
            ),
            html_link_discovery=store.load_family(ModelFamilyName.HTML_LINK_DISCOVERY),
        ),
        checkpoint_every_updates=checkpoint_every_updates,
        keyword_matcher_snapshot=keyword_matcher_snapshot,
    )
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
        class_probabilities=prediction.class_probabilities,
        base_class_probabilities=prediction.class_probabilities,
    )


def _acquire_before(lock: RLock, deadline: float | None) -> bool:
    if deadline is None:
        return lock.acquire()
    remaining = deadline - time.monotonic()
    return remaining > 0.0 and lock.acquire(timeout=remaining)


def _unavailable_link_batch(
    count: int,
) -> tuple[tuple[LearningPrediction, LearningPrediction, LearningPrediction], ...]:
    unavailable = LearningPrediction.unavailable
    return tuple((unavailable(), unavailable(), unavailable()) for _index in range(count))


def _family_lineage(family: ModelFamily) -> LearningFamilyLineage:
    with family.serialization_guard():
        return LearningFamilyLineage(
            family=family.name.value,
            model_lineage=family.lineage,
            feature_schema_version=family.ensemble.feature_schema.version,
            calibration_contract=CALIBRATION_CONTRACT,
            served_update_counter=family.ensemble.sample_count,
        )


def _family_status(family: ModelFamily) -> dict[str, object]:
    with family.serialization_guard():
        ensemble = family.ensemble
        calibration = family.calibration.report()
        return {
            "family": family.name.value,
            "sample_count": family.update_counter,
            "independent_updates": calibration["independent_updates"],
            "soft_updates": calibration["soft_updates"],
            "class_count": ensemble.class_count,
            "feature_count": ensemble.feature_count,
            "feature_bytes": ensemble.feature_bytes,
            "max_features": ensemble.max_features,
            "max_feature_bytes": ensemble.max_feature_bytes,
            "bytes_kind": "encoded-parameter-accounting",
            "calibration": {
                "independent_only": True,
                "relevance": (
                    {key: value for key, value in calibration["reward"].items() if key != "bins"}
                    if calibration["reward_paired_updates"] else None
                ),
                "classes": calibration["classes"] if calibration["classes"]["count"] else None,
            },
        }


__all__ = [
    "MAX_SERVED_UPDATE_STALENESS",
    "CoordinatorLearningRuntime",
    "build_coordinator_learning_runtime",
]


def _lexical_terms(features: FeatureVector) -> tuple[str, ...]:
    channels = {PageFeatureChannel.TEXT_TOKEN, PageFeatureChannel.NO_SPACE_NGRAM, PageFeatureChannel.DOMAIN_TERM}
    return tuple(decoded.value for index in features.indices
                 if (decoded := decode_feature_key(index)) is not None and decoded.channel in channels)


def _domain_feature_term(index: int) -> str | None:
    """Recover only the domain-term portion of a neutral lexical feature."""

    decoded = decode_feature_key(index)
    if decoded is None:
        return None
    if decoded.family == PAGE_FEATURE_FAMILY:
        return decoded.value if decoded.channel == PageFeatureChannel.DOMAIN_TERM else None
    if decoded.family != HTML_LINK_FEATURE_FAMILY:
        return None
    if decoded.channel in {
        FeatureNamespace.ANCHOR, FeatureNamespace.CONTEXT_LEFT, FeatureNamespace.CONTEXT_RIGHT,
    }:
        return decoded.value[7:] if decoded.value.startswith("domain:") else None
    if decoded.channel == FeatureNamespace.CONTEXT:
        for prefix in ("surrounding:domain:", "container:domain:"):
            if decoded.value.startswith(prefix):
                return decoded.value[len(prefix):]
    if decoded.channel == FeatureNamespace.INTERACTION and decoded.value.startswith("region:"):
        _region, separator, term = decoded.value.partition("|domain:")
        return term if separator else None
    return None
