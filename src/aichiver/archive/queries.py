"""Read-side archive queries owned by the archive application use case.

The HTTP adapter is responsible for validating query parameters and mapping
errors to status codes. SQL construction and persisted archive identity
lookups live here so they can also be used by non-HTTP callers.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from aichiver.archive.persistence import CAPTURE_MODELS
from aichiver.capture_identity import capture_second_boundary
from aichiver.db.list_search import SearchMode, numeric_id, url_search
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
)
from aichiver.time import PROJECT_EPOCH_UNIX_SECOND, PROJECT_HORIZON_UNIX_SECOND


@dataclass(frozen=True, slots=True)
class UrlIdentityCandidate:
    """A URL identity paired with its latest bounded capture probe."""

    kind: str
    url_id: int
    capture_id: int


def url_identity_page(
    db: Session, *, kinds: Sequence[str], before: tuple[int, str] | None,
    offset: int, limit: int, search: str, match: SearchMode,
    http_status: int | None, from_second: int | None, to_second: int | None,
) -> list[UrlIdentityCandidate]:
    streams = [url_identity_candidate_statement(
        kind=kind, capture_model=CAPTURE_MODELS[kind][0], url_model=CAPTURE_MODELS[kind][1],
        before=before, search=search, match=match, http_status=http_status,
        from_second=from_second, to_second=to_second, limit=offset + limit,
    ) for kind in kinds]
    merged = sa.union_all(*streams).subquery()
    rows = db.execute(sa.select(merged).order_by(merged.c.url_id.desc(), merged.c.kind.asc()).offset(offset).limit(limit + 1))
    return [UrlIdentityCandidate(kind=kind, url_id=url_id, capture_id=capture_id) for kind, url_id, capture_id in rows]


def url_identity_candidate_statement(
    *,
    kind: str,
    url_model: type[GetUrl] | type[PostUrl],
    capture_model: type[GetCapture] | type[PostCapture],
    before: tuple[int, str] | None,
    search: str,
    http_status: int | None,
    from_second: int | None,
    to_second: int | None,
    limit: int,
    match: SearchMode = "exact",
):
    """Build one lateral latest-capture probe per URL identity."""

    capture_predicates = [capture_model.url_id == url_model.id]
    capture_filter = capture_filter_expression(
        capture_model,
        http_status,
        from_second,
        to_second,
    )
    if capture_filter is not None:
        capture_predicates.append(capture_filter)
    latest_capture = (
        sa.select(capture_model.id.label("capture_id"))
        .where(*capture_predicates)
        .order_by(capture_model.id.desc())
        .limit(1)
        .correlate(url_model)
        .lateral(f"archive_{kind}_capture_candidate")
    )
    statement = (
        sa.select(
            sa.literal(kind).label("kind"),
            url_model.id.label("url_id"),
            latest_capture.c.capture_id,
        )
        .select_from(url_model)
        .join(FullDomain, FullDomain.id == url_model.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .join(latest_capture, sa.true())
    )
    if before is not None:
        before_id, before_kind = before
        statement = statement.where(url_model.id <= before_id if kind > before_kind else url_model.id < before_id)
    if search:
        statement = statement.where(url_search(url_model, search, match))
    return statement.order_by(url_model.id.desc()).limit(limit + 1)


def capture_candidates(
    db: Session, *, kinds: Sequence[str], before: tuple[int, str] | None,
    offset: int, limit: int, q: str, match: SearchMode,
    url_id: int | None, apex_domain_id: int | None,
    http_status: int | None, from_second: int | None, to_second: int | None,
) -> Sequence[sa.Row[tuple[str, int, int]]]:
    streams = []
    identity = numeric_id(q, wide=True) if q and match == "exact" else None
    search_url = bool(q) and identity is None
    for kind in kinds:
        capture, url = CAPTURE_MODELS[kind]
        statement = sa.select(sa.literal(kind).label("kind"), capture.id, capture.url_id)
        if search_url or apex_domain_id is not None:
            statement = statement.join(url, url.id == capture.url_id).join(FullDomain, FullDomain.id == url.full_domain_id)
        if search_url:
            statement = statement.join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id).where(url_search(url, q, match))
        elif identity is not None:
            statement = statement.where(capture.id == identity)
        if url_id is not None:
            statement = statement.where(capture.url_id == url_id)
        if apex_domain_id is not None:
            statement = statement.where(FullDomain.apex_domain_id == apex_domain_id)
        if before is not None:
            before_id, before_kind = before
            statement = statement.where(capture.id <= before_id if kind > before_kind else capture.id < before_id)
        conditions = capture_filter_expression(capture, http_status, from_second, to_second)
        if conditions is not None:
            statement = statement.where(conditions)
        streams.append(statement.order_by(capture.id.desc()).limit(offset + limit + 1))
    merged = sa.union_all(*streams).subquery()
    return db.execute(sa.select(merged).order_by(merged.c.id.desc(), merged.c.kind.asc()).offset(offset).limit(limit + 1)).all()


def capture_filter_expression(
    model: type[GetCapture] | type[PostCapture],
    status: int | None,
    start: int | None,
    end: int | None,
):
    conditions = []
    if status is not None:
        conditions.append(model.http_status == status)
    if start is not None:
        if start > PROJECT_HORIZON_UNIX_SECOND:
            return sa.false()
        if start >= PROJECT_EPOCH_UNIX_SECOND:
            conditions.append(
                model.id >= capture_second_boundary(start - PROJECT_EPOCH_UNIX_SECOND)
            )
    if end is not None:
        if end < PROJECT_EPOCH_UNIX_SECOND:
            return sa.false()
        if end < PROJECT_HORIZON_UNIX_SECOND:
            conditions.append(
                model.id < capture_second_boundary(end - PROJECT_EPOCH_UNIX_SECOND + 1)
            )
    if not conditions:
        return None
    return sa.and_(*conditions)


__all__ = [
    "UrlIdentityCandidate",
    "capture_candidates",
    "capture_filter_expression",
    "url_identity_candidate_statement",
    "url_identity_page",
]
