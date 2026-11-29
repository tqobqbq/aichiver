"""Transaction-bound URL helpers for trusted package operations."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
import random
from urllib.parse import unquote

from sqlalchemy import bindparam, select, tuple_, update
from sqlalchemy.orm import Session

from aichiver.db.batching import sql_batches
from aichiver.db.apex_identity import ensure_apex_ids

from site_package_sdk import (
    DiscoverySubmissionResult,
    DiscoveredLinkReference,
    LearningPrediction,
    UrlCandidate,
    UrlScoreConflict,
    UrlScoreState,
    UrlStateAccessError,
    UrlSubmissionResult,
)
from aichiver.db.models import GetUrl, GetUrlState, TopicPageLabelRecord
from aichiver.db.models.frontier import (
    FRONTIER_RANK_ADMITTED, FRONTIER_RANK_EXPLORED, FRONTIER_RANK_HOP, FRONTIER_RANK_TRUSTED,
)
from aichiver.db.enums import GetUrlErrorKind, UrlKind
from aichiver.fixed_point import clamp_fixed_point, unit_to_url_score
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.policy import FrontierPolicy
from aichiver.packages.context.packages import route_admission
from aichiver.packages.context.parent import OperationLearning, PackageAdmission
from aichiver.db.url_persistence import InitialUrlState, UrlCreation, UrlIdentityCollisionError, UrlStateMissingError, get_or_create_urls, resolve_full_domains
from aichiver.url_identity import UrlIdentity, url_identity


@dataclass(frozen=True, slots=True)
class _PreparedCandidate:
    score: int
    identity: UrlIdentity
    duplicate_of: int | None

    @property
    def canonical_url(self) -> str:
        return self.identity.canonical_url

    @property
    def apex_hostname(self) -> str:
        return self.identity.apex_hostname


@dataclass(frozen=True, slots=True)
class _Existing:
    url_id: int
    response_kind: UrlKind | None
    admitted: bool
    best_parent_pct: int | None
    frontier_rank: int
    admission_propensity: int


@dataclass(frozen=True, slots=True)
class _Admission:
    """One discovered link's frontier decision; percentile and propensity in per mille."""

    admitted: bool
    reason: str
    parent_pct: int | None = None
    rank: int = FRONTIER_RANK_HOP
    propensity: int = 1000


class DirectUrls:
    """Host-backed URL helpers, each executed in a complete SDK stage."""

    def __init__(
        self,
        session: Session,
        *,
        packages: PackageAdmission,
        learning: OperationLearning,
        current_url_id: int | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._session = session
        self._packages = packages
        self._learning = learning
        self._current_url_id = current_url_id
        self._rng = random.Random() if rng is None else rng
        self._frontier_counts: Counter[str] = Counter()
        self._prediction_staged = False

    def resolve_apex(self, url: str) -> int:
        """Return the actual URL's apex ID, registering only its domain identity.

        No frontier URL or authoring task is created. A new domain identity is
        committed separately and remains after validation/business rollback.
        Use this ID for auth accounts, or use request.apex_domain_id when known.
        """
        hostname = url_identity(url).apex_hostname
        return ensure_apex_ids(self._session, [hostname])[hostname]

    def submit(self, candidate: UrlCandidate) -> UrlSubmissionResult:
        return self.submit_many((candidate,))[0]

    def submit_many(
        self,
        candidates: Iterable[UrlCandidate],
    ) -> list[UrlSubmissionResult]:
        """Explicit business submissions queue behind the links of trusted and admitted pages."""
        prepared = _prepare_candidates((url_identity(candidate.url), candidate.score) for candidate in candidates)
        if not prepared:
            return []
        unique = [item for item in prepared if item.duplicate_of is None]
        accepted = self._target_admission(unique)
        persisted = self._persist({
            item.canonical_url: (item, InitialUrlState(score=item.score))
            for item in unique if accepted[item.canonical_url]
        }, {})
        return _results(prepared, persisted)

    def submit_discovered(
        self,
        links: Iterable[DiscoveredLinkReference],
    ) -> DiscoverySubmissionResult:
        """Decide and persist a page's discovered links in one transaction.

        A page link is admitted when its source page is trusted or ranks at the
        admission percentile, its anchor text or URL names a topic term, a
        trusted page linked to its source page (one free hop), or a small
        random draw selects it (its propensity is kept for unbiased evaluation).
        Rejected links are not persisted; admission and the best parent only
        ever improve, so a better parent later revives a pruned link.
        """
        return self.submit_identified_links((item, url_identity(item.url)) for item in links)

    def submit_identified_links(
        self, links: Iterable[tuple[DiscoveredLinkReference, UrlIdentity]],
    ) -> DiscoverySubmissionResult:
        identified = list(links)
        prepared = _prepare_candidates((identity, 0) for _, identity in identified)
        if not prepared:
            return DiscoverySubmissionResult(())
        lineage = self._learning.status_lineage()
        hop = lineage.frontier is not None and self._linked_from_trusted()
        latest = {identity.canonical_url: reference for reference, identity in identified}
        unique = [item for item in prepared if item.duplicate_of is None]
        target_accepted = self._target_admission(unique)
        targets = [item for item in unique if target_accepted[item.canonical_url]]
        existing = self._read_existing(targets)
        creations: dict[str, tuple[_PreparedCandidate, InitialUrlState]] = {}
        updates: dict[str, dict[str, object]] = {}
        for item in targets:
            url = item.canonical_url
            reference, current = latest[url], existing.get(url)
            kind = reference.kind if current is None or current.response_kind is None else current.response_kind
            decision = _decide(lineage.frontier, lineage.keyword_matcher, reference, kind, hop, self._rng.random)
            self._frontier_counts[decision.reason] += 1
            if current is None:
                if decision.admitted:
                    creations[url] = (item, InitialUrlState(
                        discovered_kind=reference.kind, best_parent_pct=decision.parent_pct,
                        frontier_rank=decision.rank, admission_propensity=decision.propensity,
                    ))
                continue
            merged = _merge(current, decision)
            if merged:
                updates[url] = merged
        persisted = self._persist(creations, updates, existing)
        return DiscoverySubmissionResult(tuple(_results(prepared, persisted)))

    def take_frontier_counts(self) -> dict[str, int]:
        """Drain this operation's admission counts for the post-COMMIT comparison log."""
        counts = dict(self._frontier_counts)
        self._frontier_counts.clear()
        return counts

    def absorb(self, other: DirectUrls) -> None:
        """Merge completed task observations before the invocation publishes once."""
        self._frontier_counts.update(other.take_frontier_counts())

    def discard_pending_feedback(self) -> None:
        """A rolled-back stage publishes nothing."""
        self._frontier_counts.clear()
        self._prediction_staged = False

    def stage_page_prediction(self, prediction: LearningPrediction) -> None:
        """Record the selected page's own estimate; a current label keeps its score."""
        if self._prediction_staged:
            raise UrlStateAccessError("page prediction is already staged")
        if self._current_url_id is None or not prediction.available:
            return
        self._session.flush()
        labeled = self._session.execute(select(TopicPageLabelRecord.url_id).where(
            TopicPageLabelRecord.url_id == self._current_url_id, TopicPageLabelRecord.label.is_not(None),
        )).first() is not None
        values: dict[str, object] = {
            "page_pct": None if prediction.percentile is None else _per_mille(prediction.percentile),
            "score_version": GetUrlState.score_version + 1,
        }
        if not labeled:
            values["score"] = unit_to_url_score(prediction.value)
        result = self._session.execute(
            update(GetUrlState).where(GetUrlState.url_id == self._current_url_id).values(**values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            raise UrlStateAccessError(f"URL state {self._current_url_id} does not exist")
        self._prediction_staged = True

    def observe_response_type(self, response) -> bool:
        """Commit response facts and recheck this URL's current snapshot before body transfer.

        A link admitted under a parent percentile must meet the bar of the
        non-page kind its response turns out to be, and a non-page endpoint
        answering with a document does not open new pages.
        """
        if self._current_url_id is None or response.url_kind is None:
            return True
        state = self._session.get(GetUrlState, self._current_url_id, with_for_update=True, populate_existing=True)
        if state is None:
            raise UrlStateAccessError(f"URL state {self._current_url_id} does not exist")
        previous_kind = state.response_kind or state.discovered_kind
        kind = response.url_kind
        state.response_kind = kind
        if state.best_parent_pct is not None and kind != previous_kind:
            frontier = self._learning.status_lineage().frontier
            if kind == UrlKind.PAGE:
                state.admitted = False
            elif frontier is not None:
                state.admitted = state.admitted and _non_page_passes(frontier, kind, state.best_parent_pct / 1000)
        if kind != UrlKind.PAGE:
            state.learning_capture_id = None
        state.score_version += 1
        if not state.admitted:
            state.last_fetch_attempted_at = datetime.now(UTC).replace(microsecond=0)
            state.last_http_status = response.status_code
            state.last_fetch_error_kind = None if 200 <= response.status_code < 300 else GetUrlErrorKind.HTTP_ERROR
        return state.admitted

    def _linked_from_trusted(self) -> bool:
        """Whether a trusted page linked to the page this operation is processing."""
        if self._current_url_id is None:
            return False
        self._session.flush()
        return self._session.scalar(
            select(GetUrlState.frontier_rank).where(GetUrlState.url_id == self._current_url_id)
        ) == FRONTIER_RANK_TRUSTED

    def _target_admission(
        self,
        unique: list[_PreparedCandidate],
    ) -> dict[str, bool]:
        """Ask each target package once for all of its candidate URLs."""
        self._session.flush()
        return route_admission(
            self._session, self._packages,
            [(item.apex_hostname, item.canonical_url) for item in unique],
        )

    def _persist(
        self,
        creations: dict[str, tuple[_PreparedCandidate, InitialUrlState]],
        updates: dict[str, dict[str, object]],
        existing: dict[str, _Existing] | None = None,
    ) -> dict[str, tuple[int, bool]]:
        """Insert admitted new URLs, apply improved facts, and map every admitted URL to its row."""
        assume_missing = existing is not None
        existing = existing or {}
        persisted = {url: (row.url_id, False) for url, row in existing.items()
                     if row.admitted or updates.get(url, {}).get("admitted")}
        rows = get_or_create_urls(self._session, [
            UrlCreation(item.identity, initial) for item, initial in creations.values()
        ], assume_missing=assume_missing) if creations else []
        persisted |= {url: (int(result.row.id), result.inserted)
                      for url, result in zip(creations, rows, strict=True)}
        self._session.flush()
        if updates:
            table = GetUrlState.__table__
            batch = sorted(({"target_url_id": existing[url].url_id, **values} for url, values in updates.items()),
                           key=lambda row: row["target_url_id"])
            for keys in {tuple(sorted(row)) for row in batch}:
                rows_with_keys = [row for row in batch if tuple(sorted(row)) == keys]
                self._session.execute(
                    table.update().where(table.c.url_id == bindparam("target_url_id")).values(
                        **{key: bindparam(key) for key in keys if key != "target_url_id"},
                        score_version=table.c.score_version + 1,
                    ), rows_with_keys,
                )
            self._session.expire_all()
        return persisted

    def get_states(self, url_ids: Iterable[int]) -> list[UrlScoreState]:
        normalized = list(url_ids)
        if not normalized:
            return []
        self._session.flush()
        statement = select(
            GetUrlState.url_id,
            GetUrlState.score,
            GetUrlState.score_version,
        )
        rows = (
            row for batch in sql_batches(dict.fromkeys(normalized))
            for row in self._session.execute(statement.where(GetUrlState.url_id.in_(batch)))
        )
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
    ) -> UrlScoreState:
        self._session.flush()
        returned = self._session.execute(
            update(GetUrlState)
            .where(GetUrlState.url_id == url_id, GetUrlState.score_version == expected_score_version)
            .values(
                score=score,
                score_version=GetUrlState.score_version + 1,
            )
            .returning(
                GetUrlState.url_id,
                GetUrlState.score,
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
                GetUrlState.score_version,
            ).where(GetUrlState.url_id == url_id)
        ).one_or_none()
        if current_row is None:
            raise UrlStateAccessError(f"URL state {url_id} does not exist")
        raise UrlScoreConflict(
            url_id=url_id,
            expected_score_version=expected_score_version,
            current=_score_state(current_row),
        )

    def suppress(self, url_id: int, reason: str) -> None:
        self._set_suppression(url_id, reason)

    def unsuppress(self, url_id: int) -> None:
        self._set_suppression(url_id, None)

    def _read_existing(
        self,
        items: list[_PreparedCandidate],
    ) -> dict[str, _Existing]:
        observations: dict[str, _Existing] = {}
        if not items:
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

        statement = (
            select(
                GetUrl.id,
                GetUrl.full_domain_id,
                GetUrl.is_https,
                GetUrl.path_digest,
                GetUrl.path,
                GetUrlState.url_id,
                GetUrlState.response_kind,
                GetUrlState.admitted,
                GetUrlState.best_parent_pct,
                GetUrlState.frontier_rank,
                GetUrlState.admission_propensity,
            )
            .select_from(GetUrl)
            .outerjoin(GetUrlState, GetUrlState.url_id == GetUrl.id)
        )
        rows = (
            row for batch in sql_batches(requested)
            for row in self._session.execute(statement.where(
                tuple_(
                    GetUrl.full_domain_id,
                    GetUrl.is_https,
                    GetUrl.path_digest,
                ).in_(batch)
            ))
        )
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
            observations[identity.canonical_url] = _Existing(
                int(row.id), row.response_kind, bool(row.admitted), row.best_parent_pct,
                int(row.frontier_rank), int(row.admission_propensity),
            )
        return observations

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



def _decide(
    frontier: FrontierPolicy | None, matcher: KeywordMatcherSnapshot | None,
    reference: DiscoveredLinkReference, kind: UrlKind, hop: bool, draw,
) -> _Admission:
    """``hop``: a trusted page linked to the source page, which therefore passes its page links once."""
    if frontier is None:
        return _Admission(kind == UrlKind.PAGE, "disabled")
    source = reference.source
    pct = source.percentile
    parent_pct = None if pct is None else _per_mille(pct)
    trusted = source.available and source.value >= frontier.trust_value
    ranked = pct is not None and pct >= frontier.admit_pct
    if kind != UrlKind.PAGE:
        passes = trusted and pct is not None and not (kind == UrlKind.ATTACHMENT and reference.presentation_dependency)
        passes = passes and _non_page_passes(frontier, kind, pct)
        rank = FRONTIER_RANK_TRUSTED if trusted else FRONTIER_RANK_ADMITTED if ranked else FRONTIER_RANK_HOP
        return _Admission(passes, "non_page" if passes else "non_page_rejected", parent_pct, rank)
    if reference.presentation_dependency:
        # An image or stylesheet URL answering with a document is no page link.
        return _Admission(False, "dependency_page")
    if trusted:
        return _Admission(True, "trusted", parent_pct, FRONTIER_RANK_TRUSTED)
    if ranked:
        return _Admission(True, "percentile", parent_pct, FRONTIER_RANK_ADMITTED)
    if matcher is not None and matcher.match(f"{reference.anchor_text} {unquote(reference.url)}").has_positive:
        return _Admission(True, "keyword", parent_pct, FRONTIER_RANK_ADMITTED)
    if hop:
        return _Admission(True, "hop", parent_pct)
    if draw() < frontier.exploration:
        return _Admission(True, "random", parent_pct, FRONTIER_RANK_EXPLORED,
                          max(1, _per_mille(frontier.exploration)))
    return _Admission(False, "pruned", parent_pct)


def _merge(current: _Existing, decision: _Admission) -> dict[str, object]:
    """Changed columns when a new parent improves an existing row; admission never regresses."""
    values: dict[str, object] = {}
    if decision.parent_pct is not None and (current.best_parent_pct is None or current.best_parent_pct < decision.parent_pct):
        values["best_parent_pct"] = decision.parent_pct
    if decision.admitted:
        if decision.rank < current.frontier_rank:
            values["frontier_rank"] = decision.rank
        if not current.admitted:
            values["admitted"] = True
            values["admission_propensity"] = decision.propensity
        elif decision.propensity > current.admission_propensity:
            values["admission_propensity"] = decision.propensity
    return values


def _non_page_passes(frontier: FrontierPolicy, kind: UrlKind, pct: float) -> bool:
    return pct >= (frontier.attachment_pct if kind == UrlKind.ATTACHMENT else frontier.resource_pct)


def _per_mille(value: float) -> int:
    return clamp_fixed_point(1000 * value, minimum=0, maximum=1000)


def _results(
    prepared: list[_PreparedCandidate], persisted: dict[str, tuple[int, bool]],
) -> list[UrlSubmissionResult]:
    first: dict[str, UrlSubmissionResult] = {}
    results: list[UrlSubmissionResult] = []
    for item in prepared:
        url = item.canonical_url
        if item.duplicate_of is not None:
            result = UrlSubmissionResult(
                outcome="duplicate", canonical_url=url, url_id=first[url].url_id, duplicate_of=item.duplicate_of,
            )
        elif url not in persisted:
            result = first[url] = UrlSubmissionResult(outcome="rejected", canonical_url=url)
        else:
            url_id, inserted = persisted[url]
            result = first[url] = UrlSubmissionResult(
                outcome="inserted" if inserted else "existing", canonical_url=url, url_id=url_id,
            )
        results.append(result)
    return results


def _prepare_candidates(candidates: Iterable[tuple[UrlIdentity, int]]) -> list[_PreparedCandidate]:
    prepared: list[_PreparedCandidate] = []
    first_index: dict[str, int] = {}
    for index, (identity, score) in enumerate(candidates):
        canonical = identity.canonical_url
        duplicate_of = first_index.get(canonical)
        if duplicate_of is None:
            first_index[canonical] = index
        prepared.append(
            _PreparedCandidate(
                score=score,
                identity=identity,
                duplicate_of=duplicate_of,
            )
        )
    return prepared


def _score_state(row: object) -> UrlScoreState:
    return UrlScoreState(url_id=row.url_id, score=row.score, score_version=row.score_version)


__all__ = ["DirectUrls"]
