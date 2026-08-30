"""Coordinator-owned learning models, prediction RPC, and checkpoints.

This is the only production composition allowed to own mutable model state.
Disposable package workers receive this object only through the read-only
``LearningPredictionHandler`` surface; parent settlement calls the explicit
recording methods after a known root transaction COMMIT.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from threading import RLock

from site_package_sdk import (
    FeatureVector,
    LearningDecisionPolicy,
    LearningFamilyLineage,
    LearningLineageSnapshot,
    LearningPrediction,
    ProcessUrlResult,
)

from aichiver.composition.status import RuntimeStatus, safe_error_kind
from aichiver.fixed_point import require_unit_interval
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.discovery.policy import (
    LearningMode,
    PolicyError,
    TopicLearningPolicy,
    load_topic_learning_policy,
)
from aichiver.learning.model.checkpoint import (
    FamilyCheckpointManifest,
    FamilyCheckpointStore,
)
from aichiver.learning.model.families import (
    FamilyPrediction,
    ModelFamilies,
    ModelFamily,
    ModelFamilyName,
    create_model_family,
)
from aichiver.link_value import aggregate_one_hop, correct_one_hop_values
from aichiver.monotonic_deadline import (
    acquire_before_deadline,
    deadline_expired,
    optional_monotonic_deadline,
)
from aichiver.site_ai.extensions.discovery_feedback import (
    DiscoveryFeedbackSummary,
    DiscoverySummaryKind,
    SelectedDiscoveryFeedback,
)
from aichiver.site_ai.extensions.fast_feedback import (
    BoundedFastFeedbackLane,
    DirectUpdateDecision,
    FastFeedbackDispatch,
    FastFeedbackReleaseReason,
    FastFeedbackSettlement,
    FastFeedbackTicket,
    LanePushResult,
    OneHopParentFrame,
    OneHopSettlementDecision,
    OneHopSettlementKind,
    build_one_hop_parent_frame,
    decide_direct_update,
    decide_immediate_exact_one_hop,
    decide_parent_frame_one_hop,
)
from aichiver.page_reward import (
    PageRewardObservation,
    PageRewardSource,
)
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    LEARNING_RPC_BATCH_MAX_ITEMS,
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

    def __post_init__(self) -> None:
        for name in ("label_id", "url_id"):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= 2**31 - 1:
                raise ValueError(f"{name} must be a positive int32 value")
        _feature_vector(self.features)
        object.__setattr__(
            self,
            "target",
            require_unit_interval(self.target, label="page rebuild target"),
        )
        weight = require_unit_interval(
            self.sample_weight,
            label="page rebuild sample_weight",
        )
        if weight == 0.0:
            raise ValueError("page rebuild sample_weight must be positive")
        object.__setattr__(self, "sample_weight", weight)


class CoordinatorLearningRuntime:
    """Serialized owner of all three online model families.

    A valid ``disabled`` policy deliberately leaves ``families``, checkpoint
    storage, and the fast lane unconstructed.  A malformed/unreadable policy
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
        if policy is not None and type(policy) is not TopicLearningPolicy:
            raise TypeError("policy must be TopicLearningPolicy or None")
        if isinstance(checkpoint_every_updates, bool) or not isinstance(
            checkpoint_every_updates,
            int,
        ):
            raise TypeError("checkpoint_every_updates must be an integer")
        if checkpoint_every_updates <= 0:
            raise ValueError("checkpoint_every_updates must be positive")
        enabled = policy is not None and policy.mode is not LearningMode.DISABLED
        if enabled:
            if type(checkpoint_store) is not FamilyCheckpointStore:
                raise TypeError("enabled learning requires a checkpoint store")
            if type(families) is not ModelFamilies:
                raise TypeError("enabled learning requires model families")
        elif checkpoint_store is not None or families is not None:
            raise ValueError("disabled learning must not construct model state")
        if policy_failure is not None and not isinstance(
            policy_failure,
            BaseException,
        ):
            raise TypeError("policy_failure must be an exception or None")
        if keyword_matcher_snapshot is not None and not callable(
            keyword_matcher_snapshot
        ):
            raise TypeError("keyword_matcher_snapshot must be callable or None")

        self.policy = policy
        self.checkpoint_store = checkpoint_store
        self.families = families
        self.checkpoint_every_updates = checkpoint_every_updates
        self._failure = policy_failure
        self._keyword_matcher_snapshot = keyword_matcher_snapshot
        self.fast_feedback_lane = (
            None
            if not enabled
            else BoundedFastFeedbackLane(
                capacity=policy.fast_feedback.capacity,
                max_burst=policy.fast_feedback.max_burst,
            )
        )
        self._lock = RLock()
        self._closed = False
        self._checkpoint_counters = {
            family.name: family.update_counter
            for family in (() if families is None else families.all())
        }
        self._last_manifests: dict[
            ModelFamilyName,
            FamilyCheckpointManifest,
        ] = {}
        self._direct_updates = 0
        self._page_rebuilds = 0
        self._page_rebuild_samples = 0
        self._exact_expansion_updates = 0
        self._weak_expansion_updates = 0
        self._lower_bound_observations = 0
        self._incomplete_summary_observations = 0
        self._ambiguous_summary_operations = 0
        self._checkpoint_failures = 0
        self._fast_push_counts = {result: 0 for result in LanePushResult}
        self._next_fast_attempt_id = 1
        self._fast_in_flight: dict[int, FastFeedbackDispatch] = {}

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
        vector = _feature_vector(features)
        normalized_deadline = optional_monotonic_deadline(deadline)
        unavailable = LearningPrediction.unavailable
        if not acquire_before_deadline(self._lock, normalized_deadline):
            return unavailable()
        try:
            if deadline_expired(normalized_deadline):
                return unavailable()
            self._require_open()
            families = self.families
            if families is None or not self.mode.predicts:
                return unavailable()
            prediction = _public_prediction(
                families.page_direct.predict(vector.indices)
            )
            return unavailable() if deadline_expired(normalized_deadline) else prediction
        finally:
            self._lock.release()

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
        *,
        deadline: float | None = None,
    ) -> tuple[tuple[LearningPrediction, LearningPrediction], ...]:
        if type(features) is not tuple:
            raise TypeError("link feature batch must be a tuple")
        if len(features) > LEARNING_RPC_BATCH_MAX_ITEMS:
            raise ValueError("link feature batch exceeds the RPC item limit")
        vectors = tuple(_feature_vector(item) for item in features)
        normalized_deadline = optional_monotonic_deadline(deadline)
        if not acquire_before_deadline(self._lock, normalized_deadline):
            return _unavailable_link_batch(len(vectors))
        try:
            if deadline_expired(normalized_deadline):
                return _unavailable_link_batch(len(vectors))
            self._require_open()
            families = self.families
            if families is None or not self.mode.predicts:
                return _unavailable_link_batch(len(vectors))
            direct = families.html_link_direct
            expansion = families.html_link_one_hop_expansion
            predictions: list[
                tuple[LearningPrediction, LearningPrediction]
            ] = []
            for item in vectors:
                if deadline_expired(normalized_deadline):
                    return _unavailable_link_batch(len(vectors))
                pair = (
                    _public_prediction(direct.predict(item.indices)),
                    _public_prediction(expansion.predict(item.indices)),
                )
                if deadline_expired(normalized_deadline):
                    return _unavailable_link_batch(len(vectors))
                predictions.append(pair)
            return tuple(predictions)
        finally:
            self._lock.release()

    def status_lineage(
        self,
        *,
        deadline: float | None = None,
    ) -> LearningLineageSnapshot:
        normalized_deadline = optional_monotonic_deadline(deadline)
        unavailable = LearningLineageSnapshot()
        if not acquire_before_deadline(self._lock, normalized_deadline):
            return unavailable
        try:
            if deadline_expired(normalized_deadline):
                return unavailable
            self._require_open()
            policy = self.policy
            families = self.families
            decision_policy = (
                None if policy is None else _decision_policy(policy)
            )
            family_rows: list[LearningFamilyLineage] = []
            if families is not None:
                for family in families.all():
                    if deadline_expired(normalized_deadline):
                        return unavailable
                    family_rows.append(_family_lineage(family))
            keyword_matcher = self._matcher_snapshot()
            if deadline_expired(normalized_deadline):
                return unavailable
            return LearningLineageSnapshot(
                families=tuple(family_rows),
                decision_policy=decision_policy,
                keyword_matcher=keyword_matcher,
            )
        finally:
            self._lock.release()

    @property
    def fast_feedback_live_count(self) -> int:
        with self._lock:
            lane = self.fast_feedback_lane
            return 0 if lane is None else lane.live_count

    def note_ordinary_dispatch(self) -> None:
        """Reset fast-burst arbitration after one ordinary dispatch."""

        with self._lock:
            self._require_open()
            lane = self.fast_feedback_lane
            if lane is not None:
                lane.note_ordinary_dispatch()

    def reserve_fast_feedback(
        self,
        operation_owner: object,
        *,
        deadline: float | None = None,
    ) -> int | None:
        """Atomically lease one lane slot to an operation-local RPC session."""

        if operation_owner is None:
            raise TypeError("operation_owner must be a private non-None object")
        normalized_deadline = optional_monotonic_deadline(deadline)
        self._require_open()
        lane = self.fast_feedback_lane
        if (
            lane is None
            or not self.mode.updates
            or deadline_expired(normalized_deadline)
        ):
            return None
        token = lane.reserve_capacity_lease(
            operation_owner,
            deadline=normalized_deadline,
        )
        if token is not None and (
            self._closed or deadline_expired(normalized_deadline)
        ):
            lane.cancel_capacity_lease(operation_owner, token)
            return None
        return token

    def commit_fast_feedback(
        self,
        operation_owner: object,
        reservation_tokens: tuple[int, ...],
        *,
        deadline: float | None = None,
    ) -> bool:
        """Transfer a known-COMMIT operation's selected leases atomically."""

        if operation_owner is None:
            raise TypeError("operation_owner must be a private non-None object")
        if type(reservation_tokens) is not tuple:
            raise TypeError("reservation_tokens must be a tuple")
        normalized_deadline = optional_monotonic_deadline(deadline)
        self._require_open()
        lane = self.fast_feedback_lane
        if lane is None or not self.mode.updates:
            return not reservation_tokens
        return lane.commit_capacity_leases(
            operation_owner,
            reservation_tokens,
            deadline=normalized_deadline,
        )

    def cancel_fast_feedback(
        self,
        operation_owner: object,
        reservation_token: int,
        *,
        deadline: float | None = None,
    ) -> bool:
        """Release one unused or failed operation-local capacity lease."""

        if operation_owner is None:
            raise TypeError("operation_owner must be a private non-None object")
        normalized_deadline = optional_monotonic_deadline(deadline)
        lane = self.fast_feedback_lane
        if lane is None:
            return False
        return lane.cancel_capacity_lease(
            operation_owner,
            reservation_token,
            deadline=normalized_deadline,
        )

    def clear_fast(
        self,
        reason: FastFeedbackReleaseReason,
        *,
        reopen: bool = False,
    ) -> int:
        """Release a round's lossable tickets, optionally opening the next one."""

        if not isinstance(reason, FastFeedbackReleaseReason):
            raise TypeError("reason must be FastFeedbackReleaseReason")
        if type(reopen) is not bool:
            raise TypeError("reopen must be a boolean")
        with self._lock:
            self._require_open()
            lane = self.fast_feedback_lane
            if lane is None:
                return 0
            lane.begin_drain()
            released = lane.clear(reason=reason)
            self._fast_in_flight.clear()
            if reopen:
                lane.reopen()
            return released

    def contains_fast_url(self, url_id: int) -> bool:
        with self._lock:
            lane = self.fast_feedback_lane
            return lane is not None and lane.contains_url(url_id)

    def reserve_fast(
        self,
        *,
        ordinary_backlog: bool,
        occupied_url_ids: Collection[int] = (),
    ) -> FastFeedbackDispatch | None:
        if type(ordinary_backlog) is not bool:
            raise TypeError("ordinary_backlog must be a boolean")
        occupied = _occupied_url_ids(occupied_url_ids)
        with self._lock:
            self._require_open()
            lane = self.fast_feedback_lane
            if lane is None:
                return None
            remaining = lane.queued_count
            while remaining > 0:
                dispatch = lane.pop(ordinary_backlog=ordinary_backlog)
                if dispatch is None:
                    return None
                if dispatch.url_id in occupied:
                    lane.release_in_flight(
                        dispatch,
                        FastFeedbackReleaseReason.ROUTE_CANCELLED,
                    )
                    remaining -= 1
                    continue
                if dispatch.url_id in self._fast_in_flight:
                    raise RuntimeError("fast-feedback URL was reserved twice")
                self._fast_in_flight[dispatch.url_id] = dispatch
                return dispatch
            return None

    def release_fast(
        self,
        url_id: int,
        reason: FastFeedbackReleaseReason,
    ) -> bool:
        normalized_url_id = _url_id(url_id)
        if not isinstance(reason, FastFeedbackReleaseReason):
            raise TypeError("reason must be FastFeedbackReleaseReason")
        with self._lock:
            self._require_open()
            dispatch = self._fast_in_flight.get(normalized_url_id)
            if dispatch is None:
                return False
            lane = self.fast_feedback_lane
            if lane is None:
                raise RuntimeError("fast-feedback dispatch lost its lane")
            lane.release_in_flight(dispatch, reason)
            self._fast_in_flight.pop(normalized_url_id)
            return True

    def permit_fast_retry(
        self,
        url_id: int,
        *,
        ordinary_backlog: bool,
    ) -> bool:
        """Apply the burst gate without transferring in-flight ownership."""

        normalized_url_id = _url_id(url_id)
        if type(ordinary_backlog) is not bool:
            raise TypeError("ordinary_backlog must be a boolean")
        with self._lock:
            self._require_open()
            dispatch = self._fast_in_flight.get(normalized_url_id)
            if dispatch is None:
                raise RuntimeError("fast-feedback retry is stale or foreign")
            lane = self.fast_feedback_lane
            if lane is None:
                raise RuntimeError("fast-feedback dispatch lost its lane")
            return lane.permit_retry(
                dispatch,
                ordinary_backlog=ordinary_backlog,
            )

    def settle_process_result(
        self,
        *,
        url_id: int,
        result: ProcessUrlResult,
        known_commit: bool,
        page_observation: PageRewardObservation | None,
        discoveries: tuple[SelectedDiscoveryFeedback, ...],
        summaries: tuple[DiscoveryFeedbackSummary, ...],
        summaries_complete: bool,
        occupied_url_ids: Collection[int] = (),
    ) -> tuple[LanePushResult, ...]:
        """Settle one returned worker result, then admit its next-hop tickets."""

        normalized_url_id = _url_id(url_id)
        if type(result) is not ProcessUrlResult:
            raise TypeError("result must be ProcessUrlResult")
        if type(known_commit) is not bool:
            raise TypeError("known_commit must be a boolean")
        if page_observation is not None and type(
            page_observation
        ) is not PageRewardObservation:
            raise TypeError(
                "page_observation must be PageRewardObservation or None"
            )
        if type(discoveries) is not tuple or any(
            type(item) is not SelectedDiscoveryFeedback for item in discoveries
        ):
            raise TypeError(
                "discoveries must be SelectedDiscoveryFeedback values"
            )
        if type(summaries) is not tuple or any(
            type(item) is not DiscoveryFeedbackSummary for item in summaries
        ):
            raise TypeError("summaries must be DiscoveryFeedbackSummary values")
        if type(summaries_complete) is not bool:
            raise TypeError("summaries_complete must be a boolean")
        occupied = _occupied_url_ids(occupied_url_ids)
        with self._lock:
            self._require_open()
            dispatch = self._fast_in_flight.get(normalized_url_id)
            parent_ticket: FastFeedbackTicket | None = None
            attach_parent_frame = False
            exact_source_summary = (
                known_commit
                and result.outcome == "completed"
                and summaries_complete
                and len(summaries) == 1
                and summaries[0].kind is DiscoverySummaryKind.EXACT
            )
            if dispatch is not None:
                lane = self.fast_feedback_lane
                if lane is None:
                    raise RuntimeError("fast-feedback dispatch lost its lane")
                try:
                    settlement = lane.begin_settlement(dispatch)
                except Exception as failure:
                    self._degrade(failure)
                    raise
                else:
                    self._fast_in_flight.pop(normalized_url_id)
                    parent_ticket = settlement.ticket
                    release_reason = (
                        FastFeedbackReleaseReason.COMPLETED_NO_UPDATE
                    )
                    try:
                        try:
                            release_reason = self._update_fast_ticket(
                                parent_ticket,
                                result=result,
                                known_commit=known_commit,
                                page_observation=page_observation,
                            )
                        except Exception as failure:
                            self._degrade(failure)
                            release_reason = (
                                FastFeedbackReleaseReason.LEARNING_FAILURE
                            )
                        try:
                            immediate_exact = self._settle_source_summaries(
                                parent_ticket,
                                result=result,
                                known_commit=known_commit,
                                summaries=summaries,
                                summaries_complete=summaries_complete,
                            )
                            if immediate_exact:
                                release_reason = (
                                    FastFeedbackReleaseReason.COMPLETED_EXACT
                                )
                        except Exception as failure:
                            self._degrade(failure)
                            release_reason = (
                                FastFeedbackReleaseReason.LEARNING_FAILURE
                            )
                        attach_parent_frame = (
                            known_commit
                            and result.outcome == "completed"
                            and summaries_complete
                            and len(summaries) == 1
                            and len(discoveries) <= 1
                            and not exact_source_summary
                        )
                    finally:
                        self._release_settlement(
                            settlement,
                            release_reason,
                        )
            if not known_commit:
                return ()
            pushed: list[LanePushResult] = []
            for discovery in discoveries:
                try:
                    pushed.append(
                        self._push_discovery_ticket(
                            discovery,
                            parent_ticket=(
                                parent_ticket if attach_parent_frame else None
                            ),
                            occupied_url_ids=occupied,
                        )
                    )
                except Exception as failure:
                    self._degrade(failure)
                    pushed.append(LanePushResult.CLOSED)
            for result_value in pushed:
                self._fast_push_counts[result_value] += 1
            return tuple(pushed)

    def _release_settlement(
        self,
        settlement: FastFeedbackSettlement,
        reason: FastFeedbackReleaseReason,
    ) -> None:
        try:
            settlement.release(reason)
        except Exception as failure:
            # Discovery leases belong to the same already-COMMIT operation.
            # A broken old-ticket release must not strand those independent
            # capacity owners before they can be converted or cancelled.
            self._degrade(failure)

    def _settle_source_summaries(
        self,
        ticket: FastFeedbackTicket,
        *,
        result: ProcessUrlResult,
        known_commit: bool,
        summaries: tuple[DiscoveryFeedbackSummary, ...],
        summaries_complete: bool,
    ) -> bool:
        """Consume call-local E1 evidence without merging helper calls."""

        if not known_commit or result.outcome != "completed" or not summaries:
            return False
        policy = self.policy
        if policy is None:
            return False
        value_policy = policy.value
        one_complete_summary = summaries_complete and len(summaries) == 1
        summary = summaries[0] if one_complete_summary else None
        if summary is not None and summary.kind is DiscoverySummaryKind.EXACT:
            exact_value = aggregate_one_hop(
                summary.authoritative_child_values,
                top_k=value_policy.aggregate_top_k,
                power=value_policy.aggregate_power,
                saturation=value_policy.aggregate_saturation,
            )
            if not ticket.expansion_prediction.available:
                return True
            decision = decide_immediate_exact_one_hop(
                ticket,
                completed=True,
                known_commit=True,
                exact_value=exact_value,
                label_trust=summary.label_trust,
                **_prediction_contract(ticket.expansion_prediction),
            )
            self.record_expansion(decision)
            return True

        if not one_complete_summary:
            self._ambiguous_summary_operations += 1
        for item in summaries:
            if not item.authoritative_child_count:
                self._incomplete_summary_observations += 1
                continue
            grounded = aggregate_one_hop(
                item.authoritative_child_values,
                top_k=value_policy.aggregate_top_k,
                power=value_policy.aggregate_power,
                saturation=value_policy.aggregate_saturation,
            )
            self.record_expansion(
                OneHopSettlementDecision(
                    OneHopSettlementKind.LOWER_BOUND_TELEMETRY,
                    ticket.current_features,
                    grounded_lower_bound=grounded,
                )
            )
        return False

    def _update_fast_ticket(
        self,
        ticket: FastFeedbackTicket,
        *,
        result: ProcessUrlResult,
        known_commit: bool,
        page_observation: PageRewardObservation | None,
    ) -> FastFeedbackReleaseReason:
        if not known_commit:
            return (
                FastFeedbackReleaseReason.DEFERRED
                if result.outcome == "deferred"
                else FastFeedbackReleaseReason.COMMIT_UNKNOWN
            )
        if result.outcome == "skipped":
            return FastFeedbackReleaseReason.SKIPPED
        if result.outcome == "deferred":
            return FastFeedbackReleaseReason.DEFERRED
        observation = page_observation
        if observation is None or observation.trust == 0.0:
            return FastFeedbackReleaseReason.INVALID_PAGE_VALUE
        self._validate_page_observation(observation)
        page_value = observation.value

        direct_updated = self._record_ticket_direct(ticket, observation)
        frame = ticket.parent_frame
        if frame is None:
            return (
                FastFeedbackReleaseReason.COMPLETED_DIRECT_ONLY
                if direct_updated
                else FastFeedbackReleaseReason.LEARNING_FAILURE
            )
        expansion_kind = self._settle_parent_expansion(
            frame,
            page_value=page_value,
            page_value_trust=observation.trust,
        )
        if not direct_updated or expansion_kind is None:
            return FastFeedbackReleaseReason.LEARNING_FAILURE
        if expansion_kind is OneHopSettlementKind.EXACT_UPDATE:
            return FastFeedbackReleaseReason.COMPLETED_EXACT
        if expansion_kind is OneHopSettlementKind.WEAK_TOP1_UPDATE:
            return FastFeedbackReleaseReason.COMPLETED_WEAK
        return FastFeedbackReleaseReason.COMPLETED_NO_UPDATE

    def _record_ticket_direct(
        self,
        ticket: FastFeedbackTicket,
        observation: PageRewardObservation,
    ) -> bool:
        """Attempt the direct head without owning expansion control flow."""

        try:
            direct = decide_direct_update(
                ticket,
                completed=True,
                known_commit=True,
                page_value=observation.value,
                page_value_trust=observation.trust,
                **_prediction_contract(ticket.direct_prediction),
            )
            if direct is None or not self.record_link_direct(direct):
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

        policy = self.policy
        if policy is None:
            self._degrade(RuntimeError("parent expansion lost its policy"))
            return None
        try:
            corrected = correct_one_hop_values(
                frame.frozen_child_values,
                frame.selected_index,
                page_value,
            )
            value_policy = policy.value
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
                completed=True,
                known_commit=True,
                observed_direct_value=page_value,
                child_page_value_trust=page_value_trust,
                corrected_aggregate=corrected_aggregate,
                grounded_lower_bound=grounded_lower_bound,
                lower_bound_saturated=(
                    grounded_lower_bound
                    >= value_policy.lower_bound_expansion_floor
            ),
            weak_expansion_scale=value_policy.weak_expansion_scale,
            weak_expansion_min_weight=(
                value_policy.weak_expansion_min_weight
            ),
            **_prediction_contract(frame.served_expansion_prediction),
            )
            updated = self.record_expansion(expansion)
            if expansion.updates_model and not updated:
                raise RuntimeError(
                    "expansion head rejected a valid parent sample"
                )
        except Exception as failure:
            self._degrade(failure)
            return None
        return expansion.kind

    def _push_discovery_ticket(
        self,
        discovery: SelectedDiscoveryFeedback,
        *,
        parent_ticket: FastFeedbackTicket | None,
        occupied_url_ids: Collection[int],
    ) -> LanePushResult:
        lane = self.fast_feedback_lane
        if lane is None or not self.mode.updates:
            return LanePushResult.CLOSED
        reservation_token = discovery.reservation_token
        if reservation_token is None:
            raise ValueError(
                "selected discovery lost its fast-feedback reservation"
            )
        try:
            parent_frame = None
            if (
                parent_ticket is not None
                and parent_ticket.expansion_prediction.available
            ):
                parent_frame = build_one_hop_parent_frame(
                    parent_ticket,
                    frozen_child_values=discovery.frozen_child_values,
                    selected_index=discovery.selected_frozen_index,
                    selected_was_prediction_top1=(
                        discovery.selected_was_prediction_top1
                    ),
                    top_dominance=discovery.top_dominance,
                    exact_after_selected=discovery.exact_after_selected,
                    existing_exact_trust=discovery.existing_exact_trust,
                    grounded_child_values=discovery.grounded_child_values,
                )
            attempt_id = self._next_fast_attempt_id
            if attempt_id > 2**63 - 1:
                raise RuntimeError("fast-feedback attempt identity exhausted")
            self._next_fast_attempt_id += 1
            ticket = FastFeedbackTicket(
                url_id=discovery.url_id,
                attempt_id=attempt_id,
                current_features=discovery.features.indices,
                direct_prediction=discovery.direct_prediction,
                expansion_prediction=discovery.expansion_prediction,
                parent_frame=parent_frame,
            )
            return lane.push_reserved(
                reservation_token,
                ticket,
                occupied_url_ids=occupied_url_ids,
            )
        except Exception:
            lane.cancel_committed_capacity_lease(reservation_token)
            raise

    def rebuild_page_family(
        self,
        sample_source: Callable[[], Iterable[PageDirectRebuildSample]],
    ) -> bool:
        """Invalidate durable page-D, rebuild from authority, then publish."""

        if not callable(sample_source):
            raise TypeError("page rebuild sample_source must be callable")
        with self._lock:
            self._require_open()
            families = self.families
            store = self.checkpoint_store
            if families is None or store is None:
                return False
            store.invalidate_family(ModelFamilyName.PAGE_DIRECT)
            samples = sample_source()
            if isinstance(samples, (str, bytes)):
                raise TypeError("page rebuild samples must be iterable")
            try:
                iterator = iter(samples)
            except TypeError as exc:
                raise TypeError("page rebuild samples must be iterable") from exc
            rebuilt = _fresh_page_family(store)
            previous_url_id = 0
            sample_count = 0
            for sample in iterator:
                if type(sample) is not PageDirectRebuildSample:
                    raise TypeError(
                        "page rebuild requires PageDirectRebuildSample values"
                    )
                if sample.url_id <= previous_url_id:
                    raise ValueError(
                        "page rebuild samples must have unique ascending url_id"
                    )
                previous_url_id = sample.url_id
                served = rebuilt.predict(sample.features.indices)
                rebuilt.update(
                    sample.features.indices,
                    sample.target,
                    sample_weight=sample.sample_weight,
                    served_prediction=served,
                )
                sample_count += 1
            manifest = None
            if sample_count:
                try:
                    manifest = store.save_family(rebuilt)
                except Exception as failure:
                    self._checkpoint_failures += 1
                    self._degrade(failure)
                    return False
            families.page_direct = rebuilt
            self._checkpoint_counters[ModelFamilyName.PAGE_DIRECT] = (
                rebuilt.update_counter
            )
            if manifest is None:
                self._last_manifests.pop(ModelFamilyName.PAGE_DIRECT, None)
            else:
                self._last_manifests[ModelFamilyName.PAGE_DIRECT] = manifest
            self._page_rebuilds += 1
            self._page_rebuild_samples = sample_count
            return True

    def record_link_direct(self, decision: DirectUpdateDecision) -> bool:
        if type(decision) is not DirectUpdateDecision:
            raise TypeError("decision must be DirectUpdateDecision")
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
            self._direct_updates += 1
            self._checkpoint_if_due(family)
            return True

    def record_expansion(
        self,
        decision: OneHopSettlementDecision,
    ) -> bool:
        if type(decision) is not OneHopSettlementDecision:
            raise TypeError("decision must be OneHopSettlementDecision")
        with self._lock:
            self._require_open()
            if decision.kind is OneHopSettlementKind.LOWER_BOUND_TELEMETRY:
                self._lower_bound_observations += 1
                return False
            if decision.kind is OneHopSettlementKind.NO_UPDATE:
                return False
            family = self._updating_family(
                ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION
            )
            if family is None:
                return False
            prediction = decision.served_prediction
            if prediction is None:
                raise ValueError("expansion update lost its served prediction")
            served = self._served_prediction(
                family,
                features=decision.features,
                prediction=prediction,
            )
            if decision.target_value is None:
                raise ValueError("expansion update is missing its target")
            previous = family.update_counter
            family.update(
                decision.features,
                decision.target_value,
                sample_weight=decision.sample_weight,
                served_prediction=served,
            )
            if family.update_counter == previous:
                return False
            if decision.kind is OneHopSettlementKind.EXACT_UPDATE:
                self._exact_expansion_updates += 1
            else:
                self._weak_expansion_updates += 1
            self._checkpoint_if_due(family)
            return True

    def checkpoint(self) -> tuple[FamilyCheckpointManifest, ...]:
        with self._lock:
            self._require_open()
            store = self.checkpoint_store
            families = self.families
            if store is None or families is None:
                return ()
            return tuple(
                manifest
                for family in families.all()
                if (manifest := self._save_family(family)) is not None
            )

    def status_snapshot(self) -> RuntimeStatus:
        with self._lock:
            closed = self._closed
            disabled = not self.enabled
            failure = self._failure
            return RuntimeStatus(
                plane="learning",
                state="stopped" if closed else "ready",
                available=not closed,
                ready=not closed and not disabled,
                degraded=failure is not None,
                disabled=disabled,
                error_kind=safe_error_kind(failure),
            )

    def observation_snapshot(self) -> dict[str, object]:
        """Bounded coordinator-local metrics; never exposed as durable API state."""

        with self._lock:
            lane = self.fast_feedback_lane
            return {
                "profile": "coordinator-learning-runtime-v1",
                "mode": self.mode.value,
                "closed": self._closed,
                "page_rebuilds": self._page_rebuilds,
                "page_rebuild_samples": self._page_rebuild_samples,
                "direct_updates": self._direct_updates,
                "exact_expansion_updates": self._exact_expansion_updates,
                "lower_bound_observations": self._lower_bound_observations,
                "incomplete_summary_observations": (
                    self._incomplete_summary_observations
                ),
                "ambiguous_summary_operations": (
                    self._ambiguous_summary_operations
                ),
                "weak_expansion_updates": self._weak_expansion_updates,
                "checkpoint_failures": self._checkpoint_failures,
                "last_error_kind": safe_error_kind(self._failure),
                "fast_push_counts": {
                    result.value: self._fast_push_counts[result]
                    for result in LanePushResult
                },
                "fast_lane_live_count": 0 if lane is None else lane.live_count,
                "fast_lane_lease_count": 0 if lane is None else lane.lease_count,
                "fast_lane_committed_lease_count": (
                    0 if lane is None else lane.committed_lease_count
                ),
                "fast_lane_frame_live_count": (
                    0 if lane is None else lane.frame_live_count
                ),
            }

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            lane = self.fast_feedback_lane
            if lane is not None:
                lane.begin_drain()
                lane.clear(reason=FastFeedbackReleaseReason.SHUTDOWN)
            self._fast_in_flight.clear()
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
        served_update_counter = prediction.served_update_counter
        model_confidence = prediction.model_confidence
        assert served_update_counter is not None
        assert model_confidence is not None
        return replace(
            family.predict(tuple(features)),
            mean_expected_value=prediction.expected_value,
            model_confidence=model_confidence,
            trust=prediction.trust,
            lineage=prediction.model_lineage,
            feature_schema_version=prediction.feature_schema_version,
            calibration_contract=prediction.calibration_contract,
            served_update_counter=served_update_counter,
        )

    def _validate_page_observation(
        self,
        observation: PageRewardObservation,
    ) -> None:
        if observation.source is not PageRewardSource.PAGE_MODEL:
            return
        prediction = observation.served_prediction
        if prediction is None:
            raise AssertionError("page-model observation lost its prediction")
        families = self.families
        if families is None:
            raise ValueError("page-model observation has no model owner")
        self._validate_prediction_contract(families.page_direct, prediction)

    @staticmethod
    def _validate_prediction_contract(
        family: ModelFamily,
        prediction: LearningPrediction,
    ) -> None:
        if type(prediction) is not LearningPrediction or not prediction.available:
            raise ValueError("served prediction must be available")
        served_update_counter = prediction.served_update_counter
        if served_update_counter is None:
            raise AssertionError("available prediction lost its update counter")
        current = family.update_counter
        if (
            served_update_counter > current
            or current - served_update_counter > MAX_SERVED_UPDATE_STALENESS
        ):
            raise ValueError("served prediction is outside the staleness bound")
        family_prediction = family.predict(())
        if (
            prediction.model_lineage != family_prediction.lineage
            or prediction.feature_schema_version
            != family_prediction.feature_schema_version
            or prediction.calibration_contract
            != family_prediction.calibration_contract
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

    def _save_family(
        self,
        family: ModelFamily,
    ) -> FamilyCheckpointManifest | None:
        store = self.checkpoint_store
        if store is None:
            self._degrade(RuntimeError("enabled learning lost its checkpoint store"))
            return None
        try:
            manifest = store.save_family(family)
        except Exception as failure:
            # Model feedback follows a known root COMMIT.  Durable checkpoint
            # failure degrades learning but must never turn that operation into
            # an apparent rollback or negative sample.
            self._checkpoint_failures += 1
            self._degrade(failure)
            return None
        else:
            self._checkpoint_counters[family.name] = family.update_counter
            self._last_manifests[family.name] = manifest
            return manifest

    def _degrade(self, failure: BaseException) -> None:
        if not isinstance(failure, BaseException):
            raise TypeError("failure must be an exception")
        self._failure = failure

    def _matcher_snapshot(self) -> KeywordMatcherSnapshot | None:
        snapshot = self._keyword_matcher_snapshot
        if snapshot is None:
            return None
        try:
            value = snapshot()
        except Exception as failure:
            self._degrade(failure)
            return None
        if type(value) is not KeywordMatcherSnapshot:
            failure = TypeError(
                "keyword matcher owner returned the wrong snapshot type"
            )
            self._degrade(failure)
            return None
        return value

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("coordinator learning runtime is closed")


def build_coordinator_learning_runtime(
    *,
    model_path: str | Path,
    checkpoint_every_updates: int,
    policy_path: str | Path | None = None,
    keyword_matcher_snapshot: Callable[[], KeywordMatcherSnapshot] | None = None,
    page_rebuild_samples: (
        Callable[[], Iterable[PageDirectRebuildSample]] | None
    ) = None,
) -> CoordinatorLearningRuntime:
    """Load link checkpoints and rebuild page-direct from authoritative X/Y."""

    if page_rebuild_samples is not None and not callable(page_rebuild_samples):
        raise TypeError("page_rebuild_samples must be callable or None")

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
    store = FamilyCheckpointStore(model_path)
    runtime = CoordinatorLearningRuntime(
        policy=policy,
        checkpoint_store=store,
        families=ModelFamilies(
            page_direct=_fresh_page_family(store),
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
    if page_rebuild_samples is not None:
        try:
            runtime.rebuild_page_family(page_rebuild_samples)
        except Exception as failure:
            runtime._degrade(failure)
    return runtime


def _fresh_page_family(store: FamilyCheckpointStore) -> ModelFamily:
    return create_model_family(
        ModelFamilyName.PAGE_DIRECT,
        member_count=store.member_count,
        alpha=store.alpha,
        beta=store.beta,
        l1=store.l1,
        l2=store.l2,
    )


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
        feedback_capacity=policy.fast_feedback.capacity,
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


def _feature_vector(value: object) -> FeatureVector:
    if type(value) is not FeatureVector:
        raise TypeError("features must be FeatureVector")
    return value


def _unavailable_link_batch(
    count: int,
) -> tuple[tuple[LearningPrediction, LearningPrediction], ...]:
    unavailable = LearningPrediction.unavailable
    return tuple((unavailable(), unavailable()) for _index in range(count))


def _family_lineage(family: ModelFamily) -> LearningFamilyLineage:
    prediction = family.predict(())
    return LearningFamilyLineage(
        family=family.name.value,
        model_lineage=prediction.lineage,
        feature_schema_version=prediction.feature_schema_version,
        calibration_contract=prediction.calibration_contract,
        served_update_counter=prediction.served_update_counter,
    )


def _url_id(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 2**31 - 1:
        raise ValueError("url_id must be a positive int32 value")
    return value


def _occupied_url_ids(value: Collection[int]) -> frozenset[int]:
    if not isinstance(value, Collection):
        raise TypeError("occupied_url_ids must be a collection")
    result: set[int] = set()
    for item in value:
        if type(item) is not int or not 1 <= item <= 2**31 - 1:
            raise ValueError("occupied URL ids must be positive int32 values")
        result.add(item)
    return frozenset(result)


def _prediction_contract(
    prediction: LearningPrediction,
) -> dict[str, object]:
    if type(prediction) is not LearningPrediction or not prediction.available:
        raise ValueError("training requires an available served prediction")
    lineage = prediction.model_lineage
    schema = prediction.feature_schema_version
    calibration = prediction.calibration_contract
    if lineage is None or schema is None or calibration is None:
        raise AssertionError("available prediction lost its model contract")
    return {
        "model_lineage": lineage,
        "feature_schema_version": schema,
        "calibration_contract": calibration,
    }


__all__ = [
    "MAX_SERVED_UPDATE_STALENESS",
    "CoordinatorLearningRuntime",
    "PageDirectRebuildSample",
    "build_coordinator_learning_runtime",
]
