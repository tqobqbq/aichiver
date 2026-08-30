"""Durable authoritative page-D observations for runtime composition."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from aichiver.application.learning.authoritative_labels import (
    authoritative_page_labels_query,
)
from aichiver.application.learning.label_authority import (
    PageLabelSource,
    page_label_source_from_code,
    page_label_target,
)
from aichiver.integer_limits import validate_signed_int32
from aichiver.page_reward import (
    AuthoritativePageRewardResolver,
    PageRewardObservation,
    PageRewardSource,
)


SessionFactory = Callable[[], Session]


class DatabaseAuthoritativePageRewardResolver:
    """Session-owning adapter for the neutral runtime resolver port."""

    __slots__ = ("_session_factory",)

    def __init__(self, session_factory: SessionFactory) -> None:
        if not callable(session_factory):
            raise TypeError("session_factory must be callable")
        self._session_factory = session_factory

    def resolve_authoritative_page_rewards(
        self,
        url_ids: tuple[int, ...],
    ) -> tuple[PageRewardObservation | None, ...]:
        requested = _url_ids(url_ids)
        if not requested:
            return ()
        with self._session_factory() as db:
            return resolve_authoritative_page_rewards(db, requested)


def resolve_authoritative_page_rewards(
    db: Session,
    url_ids: tuple[int, ...],
) -> tuple[PageRewardObservation | None, ...]:
    """Resolve human > LLM, then newest ``(created_at, id)`` per URL.

    The result is aligned exactly with the requested tuple, including duplicate
    IDs and ``None`` for unlabeled URLs.  This query intentionally has no join
    to mutable frontier projections; value and trust come only from the
    authoritative append-only label row.
    """

    requested = _url_ids(url_ids)
    if not requested:
        return ()
    unique_ids = tuple(dict.fromkeys(requested))
    rows = authoritative_page_labels_query(db, url_ids=unique_ids).all()
    observations = {
        int(row.url_id): PageRewardObservation(
            value=page_label_target(row.label),
            trust=(
                1.0
                if page_label_source_from_code(row.source_code) is PageLabelSource.HUMAN
                else float(row.confidence)
            ),
            source=PageRewardSource(page_label_source_from_code(row.source_code).value),
            authority_label_id=int(row.id),
        )
        for row in rows
    }
    return tuple(observations.get(url_id) for url_id in requested)


def build_authoritative_page_reward_resolver(
    session_factory: SessionFactory,
) -> AuthoritativePageRewardResolver:
    return DatabaseAuthoritativePageRewardResolver(session_factory)


def _url_ids(value: object) -> tuple[int, ...]:
    if type(value) is not tuple:
        raise TypeError("url_ids must be a tuple")
    for url_id in value:
        validate_signed_int32(url_id, label="url_id")
    return value


__all__ = [
    "DatabaseAuthoritativePageRewardResolver",
    "build_authoritative_page_reward_resolver",
    "resolve_authoritative_page_rewards",
]
