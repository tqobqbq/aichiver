"""Transaction-bound URL helpers for trusted package operations."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, replace
import random
import re
from typing import Protocol
from urllib.parse import urlsplit

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from site_package_sdk import (
    DiscoverySubmissionResult,
    FeatureVector,
    HtmlLinkReference,
    LearningDecisionPolicy,
    LearningLineageSnapshot,
    LearningPrediction,
    UrlCandidate,
    UrlScoreConflict,
    UrlScoreState,
    UrlStateAccessError,
    UrlSubmissionResult,
)
from aichiver.admission import (
    assess_admission_values,
    sample_admission_probability,
)
from aichiver.db.concurrency import add_or_get_on_conflict
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
)
from aichiver.integer_limits import (
    SIGNED_INT16_MAX,
    SIGNED_INT16_MIN,
    SIGNED_INT32_MAX,
    validate_signed_int32,
)
from aichiver.link_value import top_dominance, url_value
from aichiver.fixed_point import unit_to_url_score
from aichiver.scheduler.domain_identity import extract_domain_parts
from aichiver.site_ai.extensions.discovery_feedback import (
    MAX_DISCOVERY_FEEDBACK_SUMMARIES,
    MAX_SELECTED_DISCOVERY_FEEDBACKS,
    DiscoveryFeedbackSummary,
    SelectedDiscoveryFeedback,
)
from aichiver.site_ai.extensions.fast_feedback import (
    MAX_FAST_FEEDBACK_LANE_CAPACITY,
    MAX_FROZEN_CHILD_VALUES,
    FastFeedbackCandidate,
    FastFeedbackChoice,
    FastFeedbackHistory,
    RandomSource,
    select_fast_feedback,
)
from aichiver.site_ai.extensions.frontier import SuppressionChange
from aichiver.page_reward import (
    AuthoritativePageRewardResolver,
    PageRewardObservation,
)
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    LEARNING_RPC_BATCH_MAX_ITEMS,
)
from aichiver.site_ai.runtime.package_registry import (
    PackageContractError,
    PackageSnapshotError,
)
from aichiver.storage.shared import get_or_create_full_domain
from aichiver.url_identity import (
    canonical_wire_url,
    path_digest,
    persisted_url_identity,
    reconstruct_persisted_url,
)

MAX_URL_SUBMISSION_BATCH_SIZE = 1_024
MAX_URL_STATE_BATCH_SIZE = 4_096
MAX_CANONICAL_URL_BYTES = 16_384
FRONTIER_NOTIFY_CHANNEL = "aichiver_frontier"

_NOTIFY_CHANNEL_RE = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z")


class UrlIdentityCollisionError(RuntimeError):
    """A persisted path digest belongs to different request-target text."""


@dataclass(frozen=True, slots=True)
class TargetApexIdentity:
    """Route identity observed before URL admission.

    An unknown apex deliberately has a hostname but no database ID. Package 0
    makes the admission decision before that apex is persisted.
    """

    package_id: int
    apex_domain_id: int | None
    apex_hostname: str

    def __post_init__(self) -> None:
        validate_signed_int32(self.package_id, label="package_id")
        if self.apex_domain_id is not None:
            validate_signed_int32(self.apex_domain_id, label="apex_domain_id")
        if not isinstance(self.apex_hostname, str) or not self.apex_hostname:
            raise ValueError("target apex hostname must be non-empty text")


class TargetContextFactory(Protocol):
    def __call__(self, identity: TargetApexIdentity) -> object: ...


class PackageUrlRegistry(Protocol):
    def route_for_url(
        self,
        *,
        package_id: int,
        ctx: object,
        url: str,
    ) -> tuple[object, str, object]: ...


@dataclass(frozen=True, slots=True)
class _PreparedCandidate:
    candidate: UrlCandidate
    canonical_url: str
    apex_hostname: str
    duplicate_of: int | None


@dataclass(frozen=True, slots=True)
class _ApexBinding:
    apex_domain_id: int
    package_id: int


@dataclass(frozen=True, slots=True)
class _HistoryObservation:
    history: FastFeedbackHistory
    url_id: int | None
    suppressed: bool = False


class DirectUrls:
    """Public ``ctx.urls`` implementation bound to one root transaction."""

    def __init__(
        self,
        session: Session,
        *,
        packages: PackageUrlRegistry,
        target_context_factory: TargetContextFactory,
        learning: object,
        feedback_leases: object,
        current_url_id: int | None = None,
        page_reward_resolver: AuthoritativePageRewardResolver | None = None,
        notify_channel: str = FRONTIER_NOTIFY_CHANNEL,
        rng: RandomSource | None = None,
    ) -> None:
        if not isinstance(session, Session):
            raise TypeError("direct URL adapter requires a SQLAlchemy Session")
        if not callable(getattr(packages, "route_for_url", None)):
            raise TypeError("direct URL adapter requires a package registry")
        if not callable(target_context_factory):
            raise TypeError("target_context_factory must be callable")
        if learning is None:
            raise TypeError("direct URL adapter requires operation learning")
        for name in ("predict_page", "predict_links_batch", "status_lineage"):
            if not callable(getattr(learning, name, None)):
                raise TypeError(f"operation learning must define {name}()")
        for name in ("reserve", "cancel"):
            if not callable(getattr(feedback_leases, name, None)):
                raise TypeError(f"feedback lease port must define {name}()")
        if learning is feedback_leases:
            raise TypeError(
                "package learning and host-private feedback leases must be isolated"
            )
        if current_url_id is not None:
            validate_signed_int32(current_url_id, label="current_url_id")
        if page_reward_resolver is not None and not callable(
            getattr(
                page_reward_resolver,
                "resolve_authoritative_page_rewards",
                None,
            )
        ):
            raise TypeError("page_reward_resolver does not implement its port")
        if (
            not isinstance(notify_channel, str)
            or _NOTIFY_CHANNEL_RE.fullmatch(notify_channel) is None
        ):
            raise ValueError("notify_channel is not a valid PostgreSQL channel")
        if rng is not None and (
            not callable(getattr(rng, "random", None))
            or not callable(getattr(rng, "randrange", None))
        ):
            raise TypeError("rng must provide random() and randrange(stop)")
        self._session = session
        self._packages = packages
        self._target_context_factory = target_context_factory
        self._learning = learning
        self._feedback_leases = feedback_leases
        self._current_url_id = current_url_id
        self._page_reward_resolver = page_reward_resolver
        self._notify_channel = notify_channel
        self._suppression_change = SuppressionChange.unchanged()
        self._rng: RandomSource = random.Random() if rng is None else rng
        self._selected_feedback: deque[SelectedDiscoveryFeedback] = deque()
        self._discovery_summaries: deque[DiscoveryFeedbackSummary] = deque()
        self._discovery_summaries_complete = True
        self._page_reward_staged = False
        self._page_reward_observation: PageRewardObservation | None = None

    @property
    def suppression_change(self) -> SuppressionChange:
        """Return the latest operation-local change for the selected URL."""

        return self._suppression_change

    def submit(self, candidate: UrlCandidate) -> UrlSubmissionResult:
        return self.submit_many((candidate,))[0]

    def submit_many(
        self,
        candidates: Iterable[UrlCandidate],
    ) -> list[UrlSubmissionResult]:
        prepared = _prepare_candidates(candidates)
        if not prepared:
            return []
        unique = [item for item in prepared if item.duplicate_of is None]
        accepted = self._target_admission(unique)
        return self._persist_results(prepared, accepted)

    def submit_discovered_html(
        self,
        links: Iterable[HtmlLinkReference],
        *,
        source_page_score: int | None = None,
    ) -> DiscoverySubmissionResult:
        """Run the complete default HTML discovery decision in one transaction."""

        try:
            return self._submit_discovered_html(
                links,
                source_page_score=source_page_score,
            )
        except BaseException:
            # A trusted script may catch a helper failure and still complete its
            # operation.  Such a call can never contribute page-level expansion
            # gold, and later calls must not publish sidecars either.
            self._discovery_summaries_complete = False
            raise

    def _submit_discovered_html(
        self,
        links: Iterable[HtmlLinkReference],
        *,
        source_page_score: int | None,
    ) -> DiscoverySubmissionResult:

        learning = self._learning
        _source_page_score(source_page_score)
        references = _html_link_references(links)
        snapshot = _learning_status(learning)
        policy = None if snapshot is None else snapshot.decision_policy
        updates = policy is not None and policy.updates
        sidecars_enabled = (
            updates
            and self._discovery_summaries_complete
            and len(self._discovery_summaries)
            < MAX_DISCOVERY_FEEDBACK_SUMMARIES
        )
        if updates and not sidecars_enabled:
            self._discovery_summaries_complete = False
        prepared = _prepare_candidates(UrlCandidate(item.url) for item in references)
        if not prepared:
            result = DiscoverySubmissionResult(())
            if sidecars_enabled:
                self._discovery_summaries.append(
                    DiscoveryFeedbackSummary.from_authoritative_observations(
                        eligible_child_count=0,
                        authoritative_children=(),
                    )
                )
            return result
        _validate_discovery_result_size(prepared)

        indexed_unique = [
            (index, item)
            for index, item in enumerate(prepared)
            if item.duplicate_of is None
        ]
        unique = [item for _index, item in indexed_unique]
        target_accepted = self._target_admission(unique)
        target_items = [
            (index, item)
            for index, item in indexed_unique
            if target_accepted[item.canonical_url]
        ]
        if policy is None or not policy.predicts:
            submissions = self._persist_results(prepared, target_accepted)
            return DiscoverySubmissionResult(tuple(submissions))

        features = {
            item.canonical_url: references[index].features
            for index, item in indexed_unique
        }
        histories = self._read_histories(
            [item for _index, item in target_items]
        )
        feedback_items = [
            (index, item)
            for index, item in target_items
            if not histories[item.canonical_url].suppressed
        ]
        feedback_url_ids: list[int] = []
        for _index, item in feedback_items:
            url_id = histories[item.canonical_url].url_id
            if url_id is not None:
                feedback_url_ids.append(url_id)
        feedback_observations = (
            self._resolve_authoritative_page_rewards(tuple(feedback_url_ids))
            if sidecars_enabled
            else tuple(None for _url_id in feedback_url_ids)
        )
        observations_by_url = {
            url_id: observation
            for url_id, observation in zip(
                feedback_url_ids,
                feedback_observations,
                strict=True,
            )
            if observation is not None
        }
        discovery_summary: DiscoveryFeedbackSummary | None = None
        if sidecars_enabled:
            authoritative_children: list[tuple[float, float]] = []
            for _index, item in feedback_items:
                url_id = histories[item.canonical_url].url_id
                observation = observations_by_url.get(url_id)
                if observation is not None:
                    authoritative_children.append(
                        (observation.value, observation.trust)
                    )
            discovery_summary = (
                DiscoveryFeedbackSummary.from_authoritative_observations(
                    eligible_child_count=len(feedback_items),
                    authoritative_children=tuple(authoritative_children),
                )
            )
        predictions, valid_batch = _predict_links(
            learning,
            tuple(features[item.canonical_url] for _index, item in target_items),
        )
        prediction_by_url = {
            item.canonical_url: prediction
            for (_index, item), prediction in zip(target_items, predictions, strict=True)
        }
        scored = _project_candidates(
            prepared,
            prediction_by_url,
            expansion_active=policy.uses_expansion_value,
        )

        if policy.changes_admission:
            ordinary = {item.canonical_url: False for item in unique}
            for _index, item in target_items:
                direct, expansion = prediction_by_url[item.canonical_url]
                total, trust = _prediction_total(
                    direct,
                    expansion,
                    expansion_active=policy.uses_expansion_value,
                )
                if total is None or trust is None:
                    assessment = assess_admission_values(
                        threshold=policy.admission_threshold,
                        floor=policy.admission_floor,
                        cold_exploration=policy.cold_exploration,
                        mature_exploration=policy.mature_exploration,
                        learning_available=False,
                    )
                else:
                    assessment = assess_admission_values(
                        threshold=policy.admission_threshold,
                        floor=policy.admission_floor,
                        cold_exploration=policy.cold_exploration,
                        mature_exploration=policy.mature_exploration,
                        learning_available=True,
                        predicted_total=total,
                        trust=trust,
                        exploration_bonus=policy.cold_exploration,
                    )
                ordinary[item.canonical_url] = sample_admission_probability(
                    assessment,
                    draw=self._rng.random,
                )
        else:
            ordinary = dict(target_accepted)

        reserved_choice = (
            self._select_fast_feedback(
                policy=policy,
                target_items=target_items,
                histories=histories,
                predictions=prediction_by_url,
                valid_batch=valid_batch,
            )
            if sidecars_enabled
            else None
        )
        try:
            choice = None if reserved_choice is None else reserved_choice[0]
            reservation_token = (
                None if reserved_choice is None else reserved_choice[1]
            )
            final_admission = dict(ordinary)
            if choice is not None:
                final_admission[
                    prepared[choice.candidate_index].canonical_url
                ] = True
            submissions = self._persist_results(scored, final_admission)
            if choice is None:
                result = DiscoverySubmissionResult(tuple(submissions))
                if discovery_summary is not None:
                    self._discovery_summaries.append(discovery_summary)
                return result

            selected_index = choice.candidate_index
            selected = submissions[selected_index]
            if selected.url_id is None:
                raise UrlStateAccessError(
                    "selected discovery URL has no persisted identity"
                )
            selected_item = prepared[selected_index]
            selected_predictions = prediction_by_url[selected_item.canonical_url]
            assert reservation_token is not None
            feedback = _selected_feedback(
                url_id=selected.url_id,
                submission_index=selected_index,
                choice=choice,
                features=features[selected_item.canonical_url],
                selected_predictions=selected_predictions,
                canonical_targets=tuple(
                    item.canonical_url for _index, item in feedback_items
                ),
                predictions=tuple(
                    prediction_by_url[item.canonical_url][0]
                    for _index, item in feedback_items
                ),
                selected_prediction_index=next(
                    position
                    for position, (_index, item) in enumerate(feedback_items)
                    if item.canonical_url == selected_item.canonical_url
                ),
                authoritative_observations=tuple(
                    (
                        observations_by_url.get(
                            histories[item.canonical_url].url_id
                        )
                    )
                    for _index, item in feedback_items
                ),
                top_k=policy.aggregate_top_k,
                power=policy.aggregate_power,
                reservation_token=reservation_token,
            )
            result = DiscoverySubmissionResult(
                tuple(submissions),
                selected_index=selected_index,
            )
            self._publish_discovery_sidecars(discovery_summary, feedback)
            reserved_choice = None
            return result
        finally:
            if reserved_choice is not None:
                _cancel_fast_feedback(self._feedback_leases, reserved_choice[1])

    def _publish_discovery_sidecars(
        self,
        summary: DiscoveryFeedbackSummary | None,
        feedback: SelectedDiscoveryFeedback,
    ) -> None:
        if summary is not None:
            self._discovery_summaries.append(summary)
        try:
            self._selected_feedback.append(feedback)
        except BaseException:
            if summary is not None:
                published = self._discovery_summaries.pop()
                if published is not summary:
                    raise AssertionError(
                        "discovery sidecar publication lost call ordering"
                    )
            raise

    def take_selected_feedbacks(self) -> tuple[SelectedDiscoveryFeedback, ...]:
        """Drain every private choice produced by this operation exactly once."""

        drained = tuple(self._selected_feedback)
        self._selected_feedback.clear()
        return drained

    def take_discovery_summaries(self) -> tuple[DiscoveryFeedbackSummary, ...]:
        """Drain every complete-helper evidence summary exactly once."""

        drained = tuple(self._discovery_summaries)
        self._discovery_summaries.clear()
        return drained

    @property
    def discovery_summaries_complete(self) -> bool:
        return self._discovery_summaries_complete

    def stage_page_reward_observation(
        self,
        page_prediction: LearningPrediction,
    ) -> PageRewardObservation | None:
        """Stage one content-valid authoritative or trust-weighted soft D."""

        if type(page_prediction) is not LearningPrediction:
            raise TypeError("page_prediction must be LearningPrediction")
        if self._page_reward_staged:
            raise UrlStateAccessError("page reward observation is already staged")
        authoritative: PageRewardObservation | None = None
        if self._current_url_id is not None:
            authoritative = self._resolve_authoritative_page_rewards(
                (self._current_url_id,)
            )[0]
        observation = authoritative or PageRewardObservation.from_page_prediction(
            page_prediction
        )
        self._page_reward_staged = True
        self._page_reward_observation = observation
        return observation

    def take_page_reward_observation(
        self,
        *,
        public_page_reward: float | None = None,
    ) -> PageRewardObservation | None:
        """Drain host-staged D; public package reward is never its authority."""

        del public_page_reward
        observation = self._page_reward_observation
        self._page_reward_observation = None
        return observation

    def _resolve_authoritative_page_rewards(
        self,
        url_ids: tuple[int, ...],
    ) -> tuple[PageRewardObservation | None, ...]:
        if not url_ids:
            return ()
        resolver = self._page_reward_resolver
        if resolver is None:
            return tuple(None for _url_id in url_ids)
        try:
            returned = resolver.resolve_authoritative_page_rewards(url_ids)
            if type(returned) is not tuple or len(returned) != len(url_ids):
                raise TypeError(
                    "page reward resolver must return an aligned exact tuple"
                )
            for observation in returned:
                if observation is not None and (
                    type(observation) is not PageRewardObservation
                    or not observation.authoritative
                ):
                    raise TypeError(
                        "page reward resolver returned a non-authoritative observation"
                    )
            return returned
        except Exception:
            # Authority is optional learning evidence.  Resolver I/O failures
            # and malformed implementations both degrade to no labels; neither
            # may turn a valid package operation into an execution failure.
            return tuple(None for _url_id in url_ids)

    def _target_admission(
        self,
        unique: list[_PreparedCandidate],
    ) -> dict[str, bool]:
        self._session.flush()
        bindings = self._read_apex_bindings({item.apex_hostname for item in unique})
        accepted: dict[str, bool] = {}
        for item in unique:
            binding = bindings.get(item.apex_hostname)
            identity = TargetApexIdentity(
                package_id=0 if binding is None else binding.package_id,
                apex_domain_id=(None if binding is None else binding.apex_domain_id),
                apex_hostname=item.apex_hostname,
            )
            target_ctx = self._target_context_factory(identity)
            _loaded, routed_url, handler = self._packages.route_for_url(
                package_id=identity.package_id,
                ctx=target_ctx,
                url=item.canonical_url,
            )
            if routed_url != item.canonical_url:
                raise PackageContractError(
                    "package registry changed the canonical admission URL"
                )
            can_admit = getattr(handler, "can_admit_url", None)
            if not callable(can_admit):
                raise PackageContractError(
                    "routed handler must define can_admit_url(url)"
                )
            decision = can_admit(item.canonical_url)
            if type(decision) is not bool:
                raise PackageContractError("can_admit_url must return an exact bool")
            accepted[item.canonical_url] = decision
        return accepted

    def _persist_results(
        self,
        prepared: list[_PreparedCandidate],
        accepted: dict[str, bool],
    ) -> list[UrlSubmissionResult]:
        unique = [item for item in prepared if item.duplicate_of is None]
        persisted: dict[str, tuple[int, bool]] = {}
        inserted_any = False
        for item in sorted(unique, key=_persistence_lock_order):
            if not accepted[item.canonical_url]:
                continue
            url_id, inserted = self._persist(item)
            persisted[item.canonical_url] = (url_id, inserted)
            inserted_any = inserted_any or inserted
        self._session.flush()
        if inserted_any:
            self._session.execute(
                text("SELECT pg_notify(:channel, '')"),
                {"channel": self._notify_channel},
            )

        first_result: dict[str, UrlSubmissionResult] = {}
        results: list[UrlSubmissionResult] = []
        for item in prepared:
            if item.duplicate_of is not None:
                first = first_result[item.canonical_url]
                result = UrlSubmissionResult(
                    outcome="duplicate",
                    canonical_url=item.canonical_url,
                    url_id=first.url_id,
                    duplicate_of=item.duplicate_of,
                )
            elif not accepted[item.canonical_url]:
                result = UrlSubmissionResult(
                    outcome="rejected",
                    canonical_url=item.canonical_url,
                )
                first_result[item.canonical_url] = result
            else:
                url_id, inserted = persisted[item.canonical_url]
                result = UrlSubmissionResult(
                    outcome="inserted" if inserted else "existing",
                    canonical_url=item.canonical_url,
                    url_id=url_id,
                )
                first_result[item.canonical_url] = result
            results.append(result)
        return results

    def get_states(self, url_ids: Iterable[int]) -> list[UrlScoreState]:
        normalized = _state_ids(url_ids)
        if not normalized:
            return []
        self._session.flush()
        rows = self._session.execute(
            select(
                GetUrlState.url_id,
                GetUrlState.score,
                GetUrlState.topic_score,
                GetUrlState.one_hop_score,
                GetUrlState.uncertainty,
                GetUrlState.score_version,
            ).where(GetUrlState.url_id.in_(set(normalized)))
        ).all()
        states = {int(row.url_id): _score_state(row) for row in rows}
        missing = next((url_id for url_id in normalized if url_id not in states), None)
        if missing is not None:
            raise UrlStateAccessError(f"URL state {missing} does not exist")
        return [states[url_id] for url_id in normalized]

    def update_scores(
        self,
        url_id: int,
        *,
        expected_score_version: int,
        score: int,
        topic_score: int,
        one_hop_score: int | None,
        uncertainty: int,
    ) -> UrlScoreState:
        normalized_id = _state_id(url_id)
        expected = _score_version(expected_score_version)
        values = {
            "score": _score(score, label="score"),
            "topic_score": _score(topic_score, label="topic_score"),
            "one_hop_score": _optional_score(
                one_hop_score,
                label="one_hop_score",
            ),
            "uncertainty": _score(uncertainty, label="uncertainty"),
        }
        self._session.flush()
        returned = self._session.execute(
            update(GetUrlState)
            .where(
                GetUrlState.url_id == normalized_id,
                GetUrlState.score_version == expected,
                GetUrlState.score_version < SIGNED_INT32_MAX,
            )
            .values(
                **values,
                score_version=GetUrlState.score_version + 1,
            )
            .returning(
                GetUrlState.url_id,
                GetUrlState.score,
                GetUrlState.topic_score,
                GetUrlState.one_hop_score,
                GetUrlState.uncertainty,
                GetUrlState.score_version,
            )
            .execution_options(synchronize_session=False)
        ).one_or_none()
        if returned is not None:
            return _score_state(returned)

        current_row = self._session.execute(
            select(
                GetUrlState.url_id,
                GetUrlState.score,
                GetUrlState.topic_score,
                GetUrlState.one_hop_score,
                GetUrlState.uncertainty,
                GetUrlState.score_version,
            ).where(GetUrlState.url_id == normalized_id)
        ).one_or_none()
        if current_row is None:
            raise UrlStateAccessError(f"URL state {normalized_id} does not exist")
        current = _score_state(current_row)
        if current.score_version != expected:
            raise UrlScoreConflict(
                url_id=normalized_id,
                expected_score_version=expected,
                current=current,
            )
        if current.score_version == SIGNED_INT32_MAX:
            raise UrlStateAccessError(
                f"URL state {normalized_id} exhausted score_version"
            )
        raise UrlStateAccessError(f"URL state {normalized_id} could not be updated")

    def suppress(self, url_id: int, reason: str) -> None:
        normalized_id = _state_id(url_id)
        normalized_reason = _suppression_reason(reason)
        if normalized_id == self._current_url_id:
            self._suppression_change = SuppressionChange.suppress(normalized_reason)
            return
        self._set_suppression(normalized_id, normalized_reason)

    def unsuppress(self, url_id: int) -> None:
        normalized_id = _state_id(url_id)
        if normalized_id == self._current_url_id:
            self._suppression_change = SuppressionChange.unsuppress()
            return
        self._set_suppression(normalized_id, None)

    def _read_histories(
        self,
        items: list[_PreparedCandidate],
    ) -> dict[str, _HistoryObservation]:
        observations = {
            item.canonical_url: _HistoryObservation(FastFeedbackHistory.NEW, None)
            for item in items
        }
        if not observations:
            return observations

        self._session.flush()
        requested = set(observations)
        identity_parts = [persisted_url_identity(url) for url in requested]
        rows = self._session.execute(
            select(
                ApexDomain.apex_hostname.label("history_apex"),
                FullDomain.subdomain.label("history_subdomain"),
                GetUrl.is_https.label("history_is_https"),
                GetUrl.path.label("history_path"),
                GetUrl.id.label("history_url_id"),
                GetUrlState.url_id.label("history_state_url_id"),
                GetUrlState.processing_completed_count.label(
                    "history_completed_count"
                ),
                GetUrlState.suppression_reason.label("history_suppression"),
            )
            .select_from(GetUrl)
            .join(FullDomain, FullDomain.id == GetUrl.full_domain_id)
            .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
            .outerjoin(GetUrlState, GetUrlState.url_id == GetUrl.id)
            .where(
                ApexDomain.apex_hostname.in_(
                    {item.apex_hostname for item in items}
                ),
                GetUrl.path.in_({path for _scheme, _hostname, path in identity_parts}),
            )
        ).all()
        for row in rows:
            canonical = reconstruct_persisted_url(
                apex_hostname=str(row.history_apex),
                subdomain=(
                    None
                    if row.history_subdomain is None
                    else str(row.history_subdomain)
                ),
                is_https=bool(row.history_is_https),
                path=str(row.history_path),
            )
            if canonical not in requested:
                continue
            if row.history_state_url_id is None:
                raise UrlStateAccessError(
                    f"persisted GET URL {int(row.history_url_id)} is missing its state row"
                )
            observations[canonical] = _HistoryObservation(
                history=(
                    FastFeedbackHistory.EXISTING_UNFETCHED
                    if int(row.history_completed_count) == 0
                    else FastFeedbackHistory.EXISTING_FETCHED
                ),
                url_id=int(row.history_url_id),
                suppressed=row.history_suppression is not None,
            )
        return observations

    def _select_fast_feedback(
        self,
        *,
        policy: LearningDecisionPolicy,
        target_items: list[tuple[int, _PreparedCandidate]],
        histories: dict[str, _HistoryObservation],
        predictions: dict[
            str,
            tuple[LearningPrediction, LearningPrediction],
        ],
        valid_batch: bool,
    ) -> tuple[FastFeedbackChoice, int] | None:
        if not policy.updates or not target_items or not valid_batch:
            return None
        feedback_capacity = min(
            policy.feedback_capacity,
            MAX_FAST_FEEDBACK_LANE_CAPACITY,
            MAX_SELECTED_DISCOVERY_FEEDBACKS,
        )
        if len(self._selected_feedback) >= feedback_capacity:
            return None
        direct_predictions = [
            predictions[item.canonical_url][0] for _index, item in target_items
        ]
        if (
            any(not prediction.available for prediction in direct_predictions)
            or not _consistent_direct_contract(direct_predictions)
        ):
            return None
        candidates = [
            FastFeedbackCandidate(index, history.history)
            for index, item in target_items
            if not (history := histories[item.canonical_url]).suppressed
        ]
        if not candidates:
            return None
        reservation_token = _reserve_fast_feedback(self._feedback_leases)
        if reservation_token is None:
            return None
        try:
            choice = select_fast_feedback(
                candidates,
                uniform_exploration_probability=(
                    policy.uniform_exploration_probability
                ),
                lane_available=True,
                rng=self._rng,
            )
        except BaseException:
            _cancel_fast_feedback(self._feedback_leases, reservation_token)
            raise
        if choice is None:
            _cancel_fast_feedback(self._feedback_leases, reservation_token)
            return None
        return choice, reservation_token

    def _read_apex_bindings(
        self,
        hostnames: set[str],
    ) -> dict[str, _ApexBinding]:
        rows = self._session.execute(
            select(
                ApexDomain.apex_hostname,
                ApexDomain.id,
                ApexDomain.site_ai_package_id,
                ApexDomain.status,
                ApexDomain.site_ai_package_waiting,
                SiteAiPackage.is_active,
            )
            .outerjoin(
                SiteAiPackage,
                SiteAiPackage.id == ApexDomain.site_ai_package_id,
            )
            .where(ApexDomain.apex_hostname.in_(hostnames))
        ).all()
        unavailable = next(
            (
                str(row.apex_hostname)
                for row in rows
                if row.status != ApexDomainStatus.ACTIVE
                or row.site_ai_package_waiting is not False
                or row.is_active is not True
            ),
            None,
        )
        if unavailable is not None:
            raise PackageSnapshotError(
                f"target apex current package is unavailable: {unavailable}"
            )
        return {
            str(row.apex_hostname): _ApexBinding(
                apex_domain_id=int(row.id),
                package_id=int(row.site_ai_package_id),
            )
            for row in rows
        }

    def _persist(self, item: _PreparedCandidate) -> tuple[int, bool]:
        scheme, _hostname, path = persisted_url_identity(item.canonical_url)
        full_domain = get_or_create_full_domain(self._session, item.canonical_url)
        if full_domain is None:
            raise ValueError("canonical URL has no persistable domain identity")
        digest = path_digest(path)
        is_https = scheme == "https"

        def lookup() -> GetUrl | None:
            return self._session.scalar(
                select(GetUrl).where(
                    GetUrl.full_domain_id == int(full_domain.id),
                    GetUrl.is_https.is_(is_https),
                    GetUrl.path_digest == digest,
                )
            )

        row = lookup()
        inserted = False
        if row is None:
            candidate_row = GetUrl(
                full_domain_id=int(full_domain.id),
                is_https=is_https,
                path_digest=digest,
                path=path,
            )
            row = add_or_get_on_conflict(self._session, candidate_row, lookup)
            inserted = row is candidate_row
        if row.path != path:
            raise UrlIdentityCollisionError(
                "URL path digest collision does not match persisted path text"
            )
        url_id = int(row.id)
        if inserted:
            self._session.add(
                GetUrlState(
                    url_id=url_id,
                    score=item.candidate.score,
                    topic_score=item.candidate.topic_score,
                    one_hop_score=item.candidate.one_hop_score,
                    uncertainty=item.candidate.uncertainty,
                    score_version=0,
                )
            )
            self._session.flush()
        elif self._session.get(GetUrlState, url_id) is None:
            raise UrlStateAccessError(
                f"persisted GET URL {url_id} is missing its state row"
            )
        return url_id, inserted

    def _set_suppression(self, url_id: int, value: str | None) -> None:
        self._session.flush()
        result = self._session.execute(
            update(GetUrlState)
            .where(GetUrlState.url_id == url_id)
            .values(suppression_reason=value)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise UrlStateAccessError(f"URL state {url_id} does not exist")


def _html_link_references(
    links: Iterable[HtmlLinkReference],
) -> tuple[HtmlLinkReference, ...]:
    try:
        iterator = iter(links)
    except TypeError as exc:
        raise TypeError("links must be an iterable of HtmlLinkReference") from exc
    result: list[HtmlLinkReference] = []
    for index, item in enumerate(iterator):
        if index >= MAX_URL_SUBMISSION_BATCH_SIZE:
            raise ValueError(
                f"HTML discovery batch exceeds {MAX_URL_SUBMISSION_BATCH_SIZE} items"
            )
        if type(item) is not HtmlLinkReference:
            raise TypeError("HTML discovery items must be HtmlLinkReference")
        result.append(item)
    return tuple(result)


def _validate_discovery_result_size(prepared: list[_PreparedCandidate]) -> None:
    encoded = sum(len(item.canonical_url.encode("utf-8")) for item in prepared)
    if encoded > DiscoverySubmissionResult.MAX_CANONICAL_URL_BYTES:
        raise ValueError(
            "HTML discovery canonical URLs exceed "
            f"{DiscoverySubmissionResult.MAX_CANONICAL_URL_BYTES} bytes"
        )


def _source_page_score(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("source_page_score must be an integer or None")
    if not 0 <= value <= 100:
        raise ValueError("source_page_score must be in 0..100")
    return value


def _predict_links(
    learning: object,
    features: tuple[FeatureVector, ...],
) -> tuple[
    list[tuple[LearningPrediction, LearningPrediction]],
    bool,
]:
    if not features:
        return [], True
    unavailable = [
        (LearningPrediction.unavailable(), LearningPrediction.unavailable())
        for _item in features
    ]
    predict = getattr(learning, "predict_links_batch", None)
    if not callable(predict):
        return unavailable, False
    predictions: list[tuple[LearningPrediction, LearningPrediction]] = []
    for offset in range(0, len(features), LEARNING_RPC_BATCH_MAX_ITEMS):
        batch = features[offset : offset + LEARNING_RPC_BATCH_MAX_ITEMS]
        try:
            returned = predict(batch)
        except Exception:
            return unavailable, False
        if type(returned) is not list or len(returned) != len(batch):
            return unavailable, False
        for pair in returned:
            if (
                type(pair) is not tuple
                or len(pair) != 2
                or type(pair[0]) is not LearningPrediction
                or type(pair[1]) is not LearningPrediction
            ):
                return unavailable, False
            predictions.append(pair)
    return predictions, True


def _prediction_total(
    direct: LearningPrediction,
    expansion: LearningPrediction,
    *,
    expansion_active: bool,
) -> tuple[float | None, float | None]:
    if not direct.available:
        return None, None
    direct_value = float(direct.expected_value)  # guarded by available
    if expansion_active and expansion.available:
        expansion_value = float(expansion.expected_value)
        return (
            url_value(direct_value, expansion_value),
            min(direct.trust, expansion.trust),
        )
    return direct_value, direct.trust


def _project_candidates(
    prepared: list[_PreparedCandidate],
    predictions: dict[str, tuple[LearningPrediction, LearningPrediction]],
    *,
    expansion_active: bool,
) -> list[_PreparedCandidate]:
    projected: list[_PreparedCandidate] = []
    for item in prepared:
        pair = predictions.get(item.canonical_url)
        if pair is None or not pair[0].available:
            projected.append(item)
            continue
        direct, expansion = pair
        total, trust = _prediction_total(
            direct,
            expansion,
            expansion_active=expansion_active,
        )
        if total is None or trust is None:
            projected.append(item)
            continue
        candidate = UrlCandidate(
            item.canonical_url,
            score=unit_to_url_score(total),
            topic_score=unit_to_url_score(float(direct.expected_value)),
            one_hop_score=(
                unit_to_url_score(float(expansion.expected_value))
                if expansion.available
                else None
            ),
            uncertainty=unit_to_url_score(1.0 - trust),
        )
        projected.append(replace(item, candidate=candidate))
    return projected


def _consistent_direct_contract(
    predictions: list[LearningPrediction],
) -> bool:
    if not predictions or any(not item.available for item in predictions):
        return False
    first = predictions[0]
    expected = (
        first.model_lineage,
        first.feature_schema_version,
        first.calibration_contract,
        first.served_update_counter,
    )
    return all(
        (
            item.model_lineage,
            item.feature_schema_version,
            item.calibration_contract,
            item.served_update_counter,
        )
        == expected
        for item in predictions[1:]
    )


def _learning_status(learning: object) -> LearningLineageSnapshot | None:
    status = getattr(learning, "status_lineage", None)
    if not callable(status):
        return None
    try:
        snapshot = status()
        return snapshot if type(snapshot) is LearningLineageSnapshot else None
    except Exception:
        return None


def _reserve_fast_feedback(feedback_leases: object) -> int | None:
    reserve = getattr(feedback_leases, "reserve", None)
    if not callable(reserve):
        return None
    try:
        token = reserve()
    except Exception:
        return None
    if token is None:
        return None
    if type(token) is not int or not 1 <= token <= 2**63 - 1:
        return None
    return token


def _cancel_fast_feedback(
    feedback_leases: object,
    reservation_token: int,
) -> None:
    cancel = getattr(feedback_leases, "cancel", None)
    if not callable(cancel):
        return
    try:
        cancel(reservation_token)
    except Exception:
        # The parent owns operation-scoped leases and releases any remainder
        # when the RPC channel closes.  Cancellation here is best effort so it
        # never masks the original helper or persistence failure.
        pass


def _selected_feedback(
    *,
    url_id: int,
    submission_index: int,
    choice: FastFeedbackChoice,
    features: FeatureVector,
    selected_predictions: tuple[LearningPrediction, LearningPrediction],
    canonical_targets: tuple[str, ...],
    predictions: tuple[LearningPrediction, ...],
    selected_prediction_index: int,
    authoritative_observations: tuple[PageRewardObservation | None, ...],
    top_k: int,
    power: float,
    reservation_token: int,
) -> SelectedDiscoveryFeedback:
    if type(canonical_targets) is not tuple or len(canonical_targets) != len(
        predictions
    ):
        raise ValueError("canonical targets must align with predictions")
    if any(not isinstance(target, str) or not target for target in canonical_targets):
        raise ValueError("canonical targets must be non-empty text")
    if len(authoritative_observations) != len(predictions):
        raise ValueError("authoritative observations must align with predictions")
    if not 0 <= selected_prediction_index < len(predictions):
        raise ValueError("selected prediction index is outside the snapshot")
    values = tuple(float(item.expected_value) for item in predictions)
    ranked = sorted(
        range(len(values)),
        key=lambda index: (-values[index], canonical_targets[index]),
    )
    selected_dominance = top_dominance(
        values,
        selected_prediction_index,
        top_k=top_k,
        power=power,
    )

    non_selected_observations = tuple(
        observation
        for index, observation in enumerate(authoritative_observations)
        if index != selected_prediction_index and observation is not None
    )
    exact_after_selected = len(non_selected_observations) == len(values) - 1
    if exact_after_selected:
        # All non-selected D values are authoritative.  The selected slot plus
        # the strongest K of those values is a sufficient exact aggregate
        # frame even when the eligible child set is larger than K+1.
        non_selected_ranked = sorted(
            (
                index
                for index in range(len(values))
                if index != selected_prediction_index
            ),
            key=lambda index: (
                -authoritative_observations[index].value,  # type: ignore[union-attr]
                canonical_targets[index],
            ),
        )
        retained = [
            selected_prediction_index,
            *non_selected_ranked[:top_k],
        ]
        frozen = tuple(
            (
                values[index]
                if index == selected_prediction_index
                else authoritative_observations[index].value  # type: ignore[union-attr]
            )
            for index in retained
        )
        grounded = tuple(sorted(frozen[1:], reverse=True))
    else:
        # Any selected y may fall below the current cutoff.  Retaining the
        # selected slot plus the K strongest non-selected request-time q values
        # is both sufficient and minimal for weak corrected Top-K.  Partial
        # authoritative D observations remain separate lower-bound evidence;
        # mixing them into this model-completed snapshot would bias the target.
        non_selected_ranked = sorted(
            (
                index
                for index in range(len(values))
                if index != selected_prediction_index
            ),
            key=lambda index: (-values[index], canonical_targets[index]),
        )
        retained = [
            selected_prediction_index,
            *non_selected_ranked[:top_k],
        ]
        frozen = tuple(values[index] for index in retained)
        grounded = tuple(
            sorted(
                (
                    observation.value
                    for observation in non_selected_observations
                ),
                reverse=True,
            )[:MAX_FROZEN_CHILD_VALUES]
        )
    selected_frozen_index = retained.index(selected_prediction_index)
    existing_exact_trust = (
        min(observation.trust for observation in non_selected_observations)
        if exact_after_selected and non_selected_observations
        else (1.0 if exact_after_selected else None)
    )
    return SelectedDiscoveryFeedback(
        url_id=url_id,
        submission_index=submission_index,
        history=choice.history,
        selection_branch=choice.branch,
        features=features,
        direct_prediction=selected_predictions[0],
        expansion_prediction=selected_predictions[1],
        frozen_child_values=frozen,
        grounded_child_values=grounded,
        selected_frozen_index=selected_frozen_index,
        selected_was_prediction_top1=(selected_prediction_index == ranked[0]),
        top_dominance=selected_dominance,
        exact_after_selected=exact_after_selected,
        existing_exact_trust=existing_exact_trust,
        reservation_token=reservation_token,
    )


def _prepare_candidates(
    candidates: Iterable[UrlCandidate],
) -> list[_PreparedCandidate]:
    try:
        iterator = iter(candidates)
    except TypeError as exc:
        raise TypeError("candidates must be an iterable of UrlCandidate") from exc
    prepared: list[_PreparedCandidate] = []
    first_index: dict[str, int] = {}
    for index, candidate in enumerate(iterator):
        if index >= MAX_URL_SUBMISSION_BATCH_SIZE:
            raise ValueError(
                f"URL submission batch exceeds {MAX_URL_SUBMISSION_BATCH_SIZE} items"
            )
        if type(candidate) is not UrlCandidate:
            raise TypeError("URL submission items must be UrlCandidate")
        canonical = canonical_wire_url(candidate.url)
        if len(canonical.encode("utf-8")) > MAX_CANONICAL_URL_BYTES:
            raise ValueError(
                f"canonical URL exceeds {MAX_CANONICAL_URL_BYTES} UTF-8 bytes"
            )
        apex, _subdomain = extract_domain_parts(canonical)
        if not apex:
            raise ValueError("canonical URL has no persistable apex identity")
        duplicate_of = first_index.get(canonical)
        if duplicate_of is None:
            first_index[canonical] = index
        prepared.append(
            _PreparedCandidate(
                candidate=candidate,
                canonical_url=canonical,
                apex_hostname=apex,
                duplicate_of=duplicate_of,
            )
        )
    return prepared


def _persistence_lock_order(candidate: _PreparedCandidate) -> tuple[str, str, str]:
    """Follow the apex -> full-domain -> URL identity lock hierarchy."""

    hostname = urlsplit(candidate.canonical_url).hostname
    if hostname is None:
        raise ValueError("canonical URL has no hostname")
    return candidate.apex_hostname, hostname, candidate.canonical_url


def _state_ids(values: Iterable[int]) -> list[int]:
    try:
        iterator = iter(values)
    except TypeError as exc:
        raise UrlStateAccessError("url_ids must be iterable") from exc
    result: list[int] = []
    for index, value in enumerate(iterator):
        if index >= MAX_URL_STATE_BATCH_SIZE:
            raise UrlStateAccessError(
                f"URL state batch exceeds {MAX_URL_STATE_BATCH_SIZE} items"
            )
        result.append(_state_id(value))
    return result


def _state_id(value: object) -> int:
    try:
        return validate_signed_int32(value, label="url_id")
    except (TypeError, ValueError) as exc:
        raise UrlStateAccessError("url_id is not a PostgreSQL INTEGER") from exc


def _score(value: object, *, label: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not SIGNED_INT16_MIN <= value <= SIGNED_INT16_MAX
    ):
        raise UrlStateAccessError(f"{label} must be a PostgreSQL SMALLINT")
    return value


def _optional_score(value: object, *, label: str) -> int | None:
    return None if value is None else _score(value, label=label)


def _score_version(value: object) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= SIGNED_INT32_MAX
    ):
        raise UrlStateAccessError(
            f"expected_score_version must be in 0..{SIGNED_INT32_MAX}"
        )
    return value


def _score_state(row: object) -> UrlScoreState:
    try:
        return UrlScoreState(
            url_id=int(getattr(row, "url_id")),
            score=int(getattr(row, "score")),
            topic_score=int(getattr(row, "topic_score")),
            one_hop_score=_optional_score(
                getattr(row, "one_hop_score"),
                label="one_hop_score",
            ),
            uncertainty=int(getattr(row, "uncertainty")),
            score_version=int(getattr(row, "score_version")),
        )
    except (TypeError, ValueError) as exc:
        raise UrlStateAccessError("persisted URL score state is invalid") from exc


def _suppression_reason(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("suppression reason must be text")
    if not value or len(value) > 120:
        raise ValueError("suppression reason must contain 1..120 characters")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("suppression reason must not contain control characters")
    return value


__all__ = [
    "DirectUrls",
    "FRONTIER_NOTIFY_CHANNEL",
    "MAX_CANONICAL_URL_BYTES",
    "MAX_URL_STATE_BATCH_SIZE",
    "MAX_URL_SUBMISSION_BATCH_SIZE",
    "TargetApexIdentity",
    "TargetContextFactory",
    "UrlIdentityCollisionError",
]
