"""Transaction-bound URL helpers for trusted package operations."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, replace
import random

from sqlalchemy import select, tuple_, update
from sqlalchemy.orm import Session

from site_package_sdk import (
    DiscoverySubmissionResult,
    FeatureVector,
    HtmlLinkReference,
    LearningDecisionPolicy,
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
from aichiver.db.models import GetUrl, GetUrlState
from aichiver.link_value import scheduling_value
from aichiver.fixed_point import unit_to_url_score
from aichiver.crawl.learning.discovery_feedback import (
    MAX_DISCOVERY_ELIGIBLE_CHILDREN,
    MAX_DISCOVERY_FEEDBACK_SUMMARIES,
    MAX_SELECTED_DISCOVERY_FEEDBACKS,
    DiscoveryFeedbackSummary,
    SelectedDiscoveryFeedback,
)
from aichiver.crawl.frontier.fast_feedback import (
    FastFeedbackCandidate,
    FastFeedbackHistory,
    select_fast_feedback,
)
from aichiver.page_reward import (
    AuthoritativePageRewardResolver,
    PageRewardObservation,
)
from aichiver.packages.routing import apex_routes
from aichiver.packages.context.parent import OperationLearning, PackageAdmission
from aichiver.db.url_persistence import InitialUrlState, UrlCreation, UrlIdentityCollisionError, UrlStateMissingError, get_or_create_urls, resolve_full_domains
from aichiver.url_identity import UrlIdentity, url_identity


@dataclass(frozen=True, slots=True)
class _PreparedCandidate:
    candidate: UrlCandidate
    identity: UrlIdentity
    duplicate_of: int | None

    @property
    def canonical_url(self) -> str:
        return self.identity.canonical_url

    @property
    def apex_hostname(self) -> str:
        return self.identity.apex_hostname


@dataclass(frozen=True, slots=True)
class _HistoryObservation:
    history: FastFeedbackHistory
    url_id: int | None
    suppressed: bool = False


class DirectUrls:
    """Host-backed URL helpers, each executed in a complete SDK stage."""

    def __init__(
        self,
        session: Session,
        *,
        packages: PackageAdmission,
        learning: OperationLearning,
        current_url_id: int | None = None,
        page_reward_resolver: AuthoritativePageRewardResolver | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._session = session
        self._packages = packages
        self._learning = learning
        self._current_url_id = current_url_id
        self._page_reward_resolver = page_reward_resolver
        self._rng = random.Random() if rng is None else rng
        self._selected_feedback: deque[SelectedDiscoveryFeedback] = deque()
        self._fast_url_ids: list[int] = []
        self._discovery_summaries: deque[DiscoveryFeedbackSummary] = deque()
        self._discovery_summaries_complete = True
        self._page_reward_staged = False
        self._page_reward_observation: PageRewardObservation | None = None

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
    ) -> DiscoverySubmissionResult:
        """Run the complete default HTML discovery decision in one transaction."""

        try:
            return self._submit_discovered_html(links)
        except BaseException:
            # A trusted script may catch a helper failure and still complete its
            # operation.  Such a call can never contribute page-level expansion
            # gold, and later calls must not publish sidecars either.
            self._discovery_summaries_complete = False
            raise

    def _submit_discovered_html(
        self,
        links: Iterable[HtmlLinkReference],
    ) -> DiscoverySubmissionResult:

        learning = self._learning
        references = tuple(links)
        policy = learning.status_lineage().decision_policy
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
        if policy is None:
            submissions = self._persist_results(prepared, target_accepted)
            return DiscoverySubmissionResult(tuple(submissions))

        histories = self._read_histories(
            [item for _index, item in target_items]
        )
        feedback_items = [
            (index, item)
            for index, item in target_items
            if sidecars_enabled and not histories[item.canonical_url].suppressed
        ]
        feedback_url_ids: list[int] = []
        for _index, item in feedback_items:
            url_id = histories[item.canonical_url].url_id
            if url_id is not None:
                feedback_url_ids.append(url_id)
        feedback_observations = (
            self._resolve_authoritative_page_rewards(tuple(feedback_url_ids))
            if sidecars_enabled
            else ()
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
        prediction_by_url = {}
        decision_predictions = {}
        scored = prepared
        if policy.predicts:
            occurrences = [
                (index, item)
                for index, item in enumerate(prepared)
                if target_accepted[item.canonical_url]
            ]
            for start in range(0, len(occurrences), MAX_DISCOVERY_ELIGIBLE_CHILDREN):
                batch = occurrences[start:start + MAX_DISCOVERY_ELIGIBLE_CHILDREN]
                predictions = learning.predict_links_batch(
                    tuple(references[index].features for index, _item in batch)
                )
                for (_index, item), pair in zip(batch, predictions, strict=True):
                    canonical = item.canonical_url
                    # The first occurrence is the frozen training sample. Its
                    # own prediction stays paired with its original features.
                    prediction_by_url.setdefault(canonical, pair)
                    previous = decision_predictions.get(canonical)
                    if previous is None or _decision_rank(pair, policy) > _decision_rank(previous, policy):
                        decision_predictions[canonical] = pair
            scored = _project_candidates(
                prepared,
                decision_predictions,
                expansion_active=policy.uses_expansion_value,
            )

        if policy.changes_admission:
            ordinary = {item.canonical_url: False for item in unique}
            for _index, item in target_items:
                direct, expansion, discovery = decision_predictions[item.canonical_url]
                total, trust = _prediction_total(
                    direct,
                    expansion,
                    discovery,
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

        selected_index = self._select_fast_feedback(
            policy=policy,
            target_items=target_items,
            histories=histories,
        )
        final_admission = dict(ordinary)
        if selected_index is not None:
            final_admission[prepared[selected_index].canonical_url] = True
        submissions = self._persist_results(scored, final_admission)
        if selected_index is None:
            if discovery_summary is not None:
                self._discovery_summaries.append(discovery_summary)
            return DiscoverySubmissionResult(tuple(submissions))

        selected = submissions[selected_index]
        selected_item = prepared[selected_index]
        self._fast_url_ids.append(selected.url_id)
        if not (
            sidecars_enabled
            and prediction_by_url[selected_item.canonical_url][0].available
        ):
            if discovery_summary is not None:
                self._discovery_summaries.append(discovery_summary)
            return DiscoverySubmissionResult(tuple(submissions), selected_index=selected_index)
        feedback = _selected_feedback(
            url_id=selected.url_id,
            features=references[selected_index].features,
            selected_predictions=prediction_by_url[selected_item.canonical_url],
            selected_index=next(
                position
                for position, (_index, item) in enumerate(feedback_items)
                if item.canonical_url == selected_item.canonical_url
            ),
            authoritative_observations=tuple(
                observations_by_url.get(histories[item.canonical_url].url_id)
                for _index, item in feedback_items
            ),
            top_k=policy.aggregate_top_k,
        )
        if discovery_summary is not None:
            self._discovery_summaries.append(discovery_summary)
        self._selected_feedback.append(feedback)
        return DiscoverySubmissionResult(tuple(submissions), selected_index=selected_index)

    def take_selected_feedbacks(self) -> tuple[SelectedDiscoveryFeedback, ...]:
        """Drain every private choice produced by this operation exactly once."""

        drained = tuple(self._selected_feedback)
        self._selected_feedback.clear()
        return drained

    def absorb(self, other: DirectUrls) -> None:
        """Merge completed task observations before the invocation publishes once."""
        self._selected_feedback.extend(other.take_selected_feedbacks())
        self._fast_url_ids.extend(other.take_fast_url_ids())
        self._discovery_summaries.extend(other.take_discovery_summaries())
        self._discovery_summaries_complete &= other.discovery_summaries_complete
        observation = other.take_page_reward_observation()
        if observation is not None:
            self._page_reward_observation = observation

    def discard_pending_feedback(self) -> None:
        """A failed stage cannot publish speculative learning or fast-queue hints."""
        self._selected_feedback.clear()
        self._fast_url_ids.clear()
        self._discovery_summaries.clear()
        self._discovery_summaries_complete = False
        self._page_reward_observation = None
        self._page_reward_staged = False

    def take_fast_url_ids(self) -> tuple[int, ...]:
        """Drain committed fast choices independently of optional learning X/Y."""

        drained = tuple(self._fast_url_ids)
        self._fast_url_ids.clear()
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

    def take_page_reward_observation(self) -> PageRewardObservation | None:
        """Drain host-staged D; public package reward is never its authority."""

        observation = self._page_reward_observation
        self._page_reward_observation = None
        return observation

    def _resolve_authoritative_page_rewards(
        self,
        url_ids: tuple[int, ...],
    ) -> tuple[PageRewardObservation | None, ...]:
        if not url_ids:
            return ()
        return self._page_reward_resolver(url_ids)

    def _target_admission(
        self,
        unique: list[_PreparedCandidate],
    ) -> dict[str, bool]:
        """Ask each target package once for all of its candidate URLs."""
        self._session.flush()
        routes = apex_routes(self._session, {item.apex_hostname for item in unique})
        targets: dict[int, list[str]] = {}
        accepted: dict[str, bool] = {}
        for item in unique:
            route = routes.get(item.apex_hostname)
            if route is not None and route.blacklisted:
                accepted[item.canonical_url] = False
            elif route is not None and route.state in {"modifying", "unavailable"}:
                accepted[item.canonical_url] = True
            else:
                targets.setdefault(0 if route is None else route.package_id, []).append(item.canonical_url)
        for package_id, urls in targets.items():
            decisions = self._packages.can_admit_many(package_id=package_id, urls=urls)
            accepted.update(zip(urls, decisions, strict=True))
        return accepted

    def _persist_results(
        self,
        prepared: list[_PreparedCandidate],
        accepted: dict[str, bool],
    ) -> list[UrlSubmissionResult]:
        admitted = [
            item
            for item in prepared
            if item.duplicate_of is None and accepted[item.canonical_url]
        ]
        persisted = {
            item.canonical_url: (int(result.row.id), result.inserted)
            for item, result in zip(
                admitted,
                get_or_create_urls(
                    self._session,
                    [
                        UrlCreation(item.identity, _initial_state(item.candidate))
                        for item in admitted
                    ],
                ),
                strict=True,
            )
        }
        self._session.flush()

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
        normalized = list(url_ids)
        if not normalized:
            return []
        self._session.flush()
        rows = self._session.execute(
            select(
                GetUrlState.url_id,
                GetUrlState.score,
                GetUrlState.topic_score,
                GetUrlState.one_hop_score,
                GetUrlState.discovery_score,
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
        normalized_id = url_id
        expected = expected_score_version
        self._session.flush()
        returned = self._session.execute(
            update(GetUrlState)
            .where(GetUrlState.url_id == normalized_id, GetUrlState.score_version == expected)
            .values(
                score=score,
                topic_score=topic_score,
                one_hop_score=one_hop_score,
                uncertainty=uncertainty,
                score_version=GetUrlState.score_version + 1,
            )
            .returning(
                GetUrlState.url_id,
                GetUrlState.score,
                GetUrlState.topic_score,
                GetUrlState.one_hop_score,
                GetUrlState.discovery_score,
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
                GetUrlState.discovery_score,
                GetUrlState.uncertainty,
                GetUrlState.score_version,
            ).where(GetUrlState.url_id == normalized_id)
        ).one_or_none()
        if current_row is None:
            raise UrlStateAccessError(f"URL state {normalized_id} does not exist")
        raise UrlScoreConflict(
            url_id=normalized_id,
            expected_score_version=expected,
            current=_score_state(current_row),
        )

    def suppress(self, url_id: int, reason: str) -> None:
        self._set_suppression(url_id, reason)

    def unsuppress(self, url_id: int) -> None:
        self._set_suppression(url_id, None)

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
        identities = [item.identity for item in items]
        # Resolving this batch's domains first lets the row match run on the
        # persisted (full_domain_id, is_https, path_digest) identity index
        # instead of an apex-set by path-set product.
        requested = {
            (int(domain.id), identity.is_https, identity.digest): identity
            for identity, domain in zip(
                identities,
                resolve_full_domains(self._session, identities),
                strict=True,
            )
            if domain is not None
        }
        if not requested:
            return observations

        rows = self._session.execute(
            select(
                GetUrl.id,
                GetUrl.full_domain_id,
                GetUrl.is_https,
                GetUrl.path_digest,
                GetUrl.path,
                GetUrlState.url_id,
                GetUrlState.processing_completed_count,
                GetUrlState.suppression_reason,
            )
            .select_from(GetUrl)
            .outerjoin(GetUrlState, GetUrlState.url_id == GetUrl.id)
            .where(
                tuple_(
                    GetUrl.full_domain_id,
                    GetUrl.is_https,
                    GetUrl.path_digest,
                ).in_(list(requested))
            )
        ).all()
        for row in rows:
            identity = requested[
                (int(row.full_domain_id), bool(row.is_https), row.path_digest)
            ]
            if row.path != identity.path:
                raise UrlIdentityCollisionError(
                    "URL path digest collision does not match persisted path text"
                )
            if row.url_id is None:
                raise UrlStateMissingError(
                    f"persisted GET URL {int(row.id)} is missing its 1:1 state row"
                )
            observations[identity.canonical_url] = _HistoryObservation(
                history=(
                    FastFeedbackHistory.EXISTING_UNFETCHED
                    if int(row.processing_completed_count) == 0
                    else FastFeedbackHistory.EXISTING_FETCHED
                ),
                url_id=int(row.id),
                suppressed=row.suppression_reason is not None,
            )
        return observations

    def _select_fast_feedback(
        self,
        *,
        policy: LearningDecisionPolicy,
        target_items: list[tuple[int, _PreparedCandidate]],
        histories: dict[str, _HistoryObservation],
    ) -> int | None:
        if len(self._fast_url_ids) >= MAX_SELECTED_DISCOVERY_FEEDBACKS:
            return None
        candidates = [
            FastFeedbackCandidate(index, history.history)
            for index, item in target_items
            if not (history := histories[item.canonical_url]).suppressed
        ]
        return select_fast_feedback(
            candidates,
            fast_feedback_probability=policy.fast_feedback_probability,
            uniform_exploration_probability=policy.uniform_exploration_probability,
            rng=self._rng,
        )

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






def _prediction_total(
    direct: LearningPrediction,
    expansion: LearningPrediction,
    discovery: LearningPrediction,
    *,
    expansion_active: bool,
) -> tuple[float | None, float | None]:
    if not direct.available:
        return None, None
    direct_value = float(direct.expected_value)  # guarded by available
    discovery_value = float(discovery.expected_value) * discovery.trust if discovery.available else 0.0
    expansion_value = float(expansion.expected_value) if expansion_active and expansion.available else 0.0
    trust = min(direct.trust, expansion.trust) if expansion_active and expansion.available else direct.trust
    return scheduling_value(direct_value, expansion_value, discovery_value), trust


def _decision_rank(
    pair: tuple[LearningPrediction, LearningPrediction, LearningPrediction],
    policy: LearningDecisionPolicy,
) -> float:
    value, _trust = _prediction_total(*pair, expansion_active=policy.uses_expansion_value)
    return -1.0 if value is None else value


def _project_candidates(
    prepared: list[_PreparedCandidate],
    predictions: dict[str, tuple[LearningPrediction, LearningPrediction, LearningPrediction]],
    *,
    expansion_active: bool,
) -> list[_PreparedCandidate]:
    projected: list[_PreparedCandidate] = []
    for item in prepared:
        pair = predictions.get(item.canonical_url)
        if pair is None or not pair[0].available:
            projected.append(item)
            continue
        direct, expansion, discovery = pair
        total, trust = _prediction_total(
            direct,
            expansion,
            discovery,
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
            discovery_score=(
                unit_to_url_score(float(discovery.expected_value) * discovery.trust)
                if discovery.available else None
            ),
            uncertainty=unit_to_url_score(1.0 - trust),
        )
        projected.append(replace(item, candidate=candidate))
    return projected


def _selected_feedback(
    *,
    url_id: int,
    features: FeatureVector,
    selected_predictions: tuple[LearningPrediction, LearningPrediction, LearningPrediction],
    selected_index: int,
    authoritative_observations: tuple[PageRewardObservation | None, ...],
    top_k: int,
) -> SelectedDiscoveryFeedback:
    non_selected_observations = tuple(
        observation
        for index, observation in enumerate(authoritative_observations)
        if index != selected_index and observation is not None
    )
    exact_after_selected = (
        len(non_selected_observations) == len(authoritative_observations) - 1
    )
    # Only actual observations contribute. The strongest K remain sufficient
    # after the selected child's new value is added to the aggregate.
    grounded = tuple(sorted(
        (observation.value for observation in non_selected_observations),
        reverse=True,
    )[:top_k])
    existing_exact_trust = (
        min((observation.trust for observation in non_selected_observations), default=1.0)
        if exact_after_selected else None
    )
    return SelectedDiscoveryFeedback(
        url_id=url_id,
        features=features,
        direct_prediction=selected_predictions[0],
        expansion_prediction=selected_predictions[1],
        discovery_prediction=selected_predictions[2],
        grounded_child_values=grounded,
        exact_after_selected=exact_after_selected,
        existing_exact_trust=existing_exact_trust,
    )


def _prepare_candidates(candidates: Iterable[UrlCandidate]) -> list[_PreparedCandidate]:
    prepared: list[_PreparedCandidate] = []
    first_index: dict[str, int] = {}
    for index, candidate in enumerate(candidates):
        identity = url_identity(candidate.url)
        canonical = identity.canonical_url
        duplicate_of = first_index.get(canonical)
        if duplicate_of is None:
            first_index[canonical] = index
        prepared.append(
            _PreparedCandidate(
                candidate=candidate,
                identity=identity,
                duplicate_of=duplicate_of,
            )
        )
    return prepared


def _initial_state(candidate: UrlCandidate) -> InitialUrlState:
    """Seed values applied only when persistence inserts the URL row itself."""

    return InitialUrlState(
        score=candidate.score,
        topic_score=candidate.topic_score,
        one_hop_score=candidate.one_hop_score,
        discovery_score=candidate.discovery_score,
        uncertainty=candidate.uncertainty,
    )


def _score_state(row: object) -> UrlScoreState:
    return UrlScoreState(
        url_id=row.url_id, score=row.score, topic_score=row.topic_score,
        one_hop_score=row.one_hop_score, uncertainty=row.uncertainty,
        score_version=row.score_version, discovery_score=row.discovery_score,
    )


__all__ = ["DirectUrls"]
