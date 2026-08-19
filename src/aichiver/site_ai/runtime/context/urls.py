"""Transaction-bound URL helpers for trusted package operations."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import re
from typing import Protocol
from urllib.parse import urlsplit

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from site_package_sdk import (
    UrlCandidate,
    UrlScoreConflict,
    UrlScoreState,
    UrlStateAccessError,
    UrlSubmissionResult,
)
from aichiver.db.concurrency import add_or_get_on_conflict
from aichiver.db.enums import ApexDomainStatus
from aichiver.db.models import ApexDomain, GetUrl, GetUrlState, SiteAiPackage
from aichiver.integer_limits import (
    SIGNED_INT16_MAX,
    SIGNED_INT16_MIN,
    SIGNED_INT32_MAX,
    validate_signed_int32,
)
from aichiver.scheduler.domain_identity import extract_domain_parts
from aichiver.site_ai.extensions.frontier import SuppressionChange
from aichiver.site_ai.runtime.package_registry import (
    PackageContractError,
    PackageSnapshotError,
)
from aichiver.storage.shared import get_or_create_full_domain
from aichiver.url_identity import (
    canonical_wire_url,
    path_digest,
    persisted_url_identity,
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


class DirectUrls:
    """Public ``ctx.urls`` implementation bound to one root transaction."""

    def __init__(
        self,
        session: Session,
        *,
        packages: PackageUrlRegistry,
        target_context_factory: TargetContextFactory,
        current_url_id: int | None = None,
        notify_channel: str = FRONTIER_NOTIFY_CHANNEL,
    ) -> None:
        if not isinstance(session, Session):
            raise TypeError("direct URL adapter requires a SQLAlchemy Session")
        if not callable(getattr(packages, "route_for_url", None)):
            raise TypeError("direct URL adapter requires a package registry")
        if not callable(target_context_factory):
            raise TypeError("target_context_factory must be callable")
        if current_url_id is not None:
            validate_signed_int32(current_url_id, label="current_url_id")
        if (
            not isinstance(notify_channel, str)
            or _NOTIFY_CHANNEL_RE.fullmatch(notify_channel) is None
        ):
            raise ValueError("notify_channel is not a valid PostgreSQL channel")
        self._session = session
        self._packages = packages
        self._target_context_factory = target_context_factory
        self._current_url_id = current_url_id
        self._notify_channel = notify_channel
        self._suppression_change = SuppressionChange.unchanged()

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

        self._session.flush()
        unique = [item for item in prepared if item.duplicate_of is None]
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
        uncertainty: int,
    ) -> UrlScoreState:
        normalized_id = _state_id(url_id)
        expected = _score_version(expected_score_version)
        values = {
            "score": _score(score, label="score"),
            "topic_score": _score(topic_score, label="topic_score"),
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
