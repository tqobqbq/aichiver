"""Read-side archive queries owned by the archive application use case.

The HTTP adapter is responsible for validating query parameters and mapping
errors to status codes.  SQL construction and persisted archive identity
lookups live here so they can also be used by non-HTTP callers.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session, load_only

from aichiver.capture_identity import (
    CAPTURE_GENERATOR_SLOT,
    capture_second_boundary,
    unpack_capture_id,
)
from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
)
from aichiver.replay.capture_lookup import (
    ReplayGraphError,
    ReplaySelection,
    capture_selection,
    capture_selections,
)
from aichiver.scheduler.domain_identity import extract_domain_parts
from aichiver.time import (
    PROJECT_EPOCH_UTC,
    PROJECT_SECOND_HORIZON_UTC,
    PROJECT_SECOND_MAX,
    unix_seconds,
)
from aichiver.url_identity import (
    path_digest,
    persisted_url_identity,
    reconstruct_persisted_url,
)


_PROJECT_EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)
_PROJECT_HORIZON_UNIX_SECOND = unix_seconds(PROJECT_SECOND_HORIZON_UTC)


class ArchiveQueryError(ValueError):
    """A persisted archive row could not be represented safely."""


@dataclass(frozen=True, slots=True)
class UrlIdentityCandidate:
    """A URL identity paired with its latest bounded capture probe."""

    kind: str
    url_id: int
    original_url: str
    capture_id: int


def post_urls_for_identity(db: Session, url: str) -> tuple[PostUrl, ...]:
    """Return POST identities matching the canonical persisted URL parts."""

    scheme, _hostname, path = persisted_url_identity(url)
    apex, subdomain = extract_domain_parts(url)
    if not apex:
        return ()
    rows = (
        db.query(PostUrl)
        .join(FullDomain, FullDomain.id == PostUrl.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .filter(
            ApexDomain.apex_hostname == apex,
            FullDomain.subdomain == subdomain,
            PostUrl.is_https.is_(scheme == "https"),
            PostUrl.path_digest == path_digest(path),
            PostUrl.path == path,
        )
        .all()
    )
    return tuple(rows)


def recent_execution_selections(
    db: Session,
    *,
    capture_kind: str,
    max_id: int | None,
    limit: int,
) -> list[ReplaySelection]:
    """Load and graph-verify one bounded branch of recent executions."""

    model = GetCapture if capture_kind == "get" else PostCapture
    query = db.query(model).options(load_only(model.id))
    if max_id is not None:
        query = query.filter(model.id <= max_id)
    capture_ids = [
        int(row.id)
        for row in query.order_by(model.id.desc()).limit(limit + 1).all()
    ]
    try:
        return capture_selections(
            db,
            capture_kind=capture_kind,
            capture_ids=capture_ids,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        raise ReplayGraphError(
            f"recent {capture_kind} Capture identity is invalid"
        ) from exc


def execution_selection(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> ReplaySelection | None:
    """Load one graph-verified execution trace root."""

    return capture_selection(
        db,
        capture_kind=capture_kind,
        capture_id=capture_id,
    )


def capture_selection_read_boundary(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> ReplaySelection | None:
    """Verify a capture and close the read transaction before external work."""

    try:
        return execution_selection(
            db,
            capture_kind=capture_kind,
            capture_id=capture_id,
        )
    finally:
        db.rollback()


def validate_archive_selection(
    selection: ReplaySelection,
    *,
    kind: str,
    capture_id: int,
    url_ids: set[int],
    original_url: str,
) -> None:
    """Require a verified selection to match the requested archive identity."""

    if not isinstance(selection, ReplaySelection) or selection.kind != kind:
        raise ReplayGraphError("Capture verifier returned the wrong kind")
    if (
        selection.artifact is None
        or not isinstance(selection.response_content_type, str)
        or not selection.response_content_type.strip()
    ):
        raise ReplayGraphError("Capture response graph is incomplete")
    if kind == "get":
        if not isinstance(selection.capture, GetCapture) or not isinstance(
            selection.url,
            GetUrl,
        ):
            raise ReplayGraphError("GET Capture verifier returned the wrong graph")
    elif kind == "post":
        if not isinstance(selection.capture, PostCapture) or not isinstance(
            selection.url,
            PostUrl,
        ):
            raise ReplayGraphError("POST Capture verifier returned the wrong graph")
        if (
            selection.request_artifact is None
            or not isinstance(selection.request_content_type, str)
            or not selection.request_content_type.strip()
        ):
            raise ReplayGraphError("POST request graph is incomplete")
    else:
        raise ReplayGraphError("Capture verifier returned an unsupported kind")

    actual_capture_id = _integer_id(selection.capture.id, "Capture id")
    if unpack_capture_id(actual_capture_id).generator_slot != CAPTURE_GENERATOR_SLOT:
        raise ReplayGraphError("Capture uses an unsupported generator slot")
    if actual_capture_id != capture_id:
        raise ReplayGraphError("Capture verifier returned a different identity")
    capture_url_id = _integer_id(selection.capture.url_id, "Capture URL id")
    selection_url_id = _integer_id(selection.url.id, "URL id")
    if capture_url_id != selection_url_id or selection_url_id not in url_ids:
        raise ReplayGraphError("Capture belongs to a different URL identity")
    if selection.original_url != original_url:
        raise ReplayGraphError("Capture belongs to a different URL identity")


def _integer_id(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ReplayGraphError(f"{label} must be an integer")
    return value


def url_identity_candidates(
    db: Session,
    *,
    kind: str,
    after_id: int,
    search: str,
    http_status: int | None,
    from_second: int | None,
    to_second: int | None,
    limit: int,
) -> list[UrlIdentityCandidate]:
    """Load a bounded page of identities that have at least one capture."""

    url_model, capture_model = _archive_models(kind)
    statement = url_identity_candidate_statement(
        kind=kind,
        url_model=url_model,
        capture_model=capture_model,
        after_id=after_id,
        search=search,
        http_status=http_status,
        from_second=from_second,
        to_second=to_second,
        limit=limit,
    )
    rows = db.execute(statement).all()
    try:
        return [
            UrlIdentityCandidate(
                kind=kind,
                url_id=url_id,
                original_url=reconstruct_persisted_url(
                    apex_hostname=apex_hostname,
                    subdomain=subdomain,
                    is_https=is_https,
                    path=path,
                ),
                capture_id=capture_id,
            )
            for (
                url_id,
                is_https,
                path,
                subdomain,
                apex_hostname,
                capture_id,
            ) in rows
        ]
    except (TypeError, ValueError, OverflowError) as exc:
        raise ArchiveQueryError("archive capture graph unavailable") from exc


def url_identity_candidate_statement(
    *,
    kind: str,
    url_model: type[GetUrl] | type[PostUrl],
    capture_model: type[GetCapture] | type[PostCapture],
    after_id: int,
    search: str,
    http_status: int | None,
    from_second: int | None,
    to_second: int | None,
    limit: int,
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
            url_model.id.label("url_id"),
            url_model.is_https,
            url_model.path,
            FullDomain.subdomain,
            ApexDomain.apex_hostname,
            latest_capture.c.capture_id,
        )
        .select_from(url_model)
        .join(FullDomain, FullDomain.id == url_model.full_domain_id)
        .join(ApexDomain, ApexDomain.id == FullDomain.apex_domain_id)
        .join(latest_capture, sa.true())
        .where(url_model.id > after_id)
    )
    if search:
        statement = statement.where(url_component_search(url_model, search))
    return statement.order_by(url_model.id.asc()).limit(limit + 1)


def url_component_search(model: type[GetUrl] | type[PostUrl], value: str):
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    return sa.or_(
        ApexDomain.apex_hostname.ilike(pattern, escape="\\"),
        FullDomain.subdomain.ilike(pattern, escape="\\"),
        model.path.ilike(pattern, escape="\\"),
    )


def history_capture_ids(
    db: Session,
    *,
    kind: str,
    url_ids: set[int],
    kind_order: int,
    http_status: int | None,
    from_second: int | None,
    to_second: int | None,
    before: tuple[int, int, int] | None,
    limit: int,
) -> list[int]:
    """Return capture ids for one history branch, including lookahead."""

    _, model = _archive_models(kind)
    query = db.query(model.id).filter(model.url_id.in_(url_ids))
    time_filter = capture_filter_expression(
        model,
        http_status,
        from_second,
        to_second,
    )
    if time_filter is not None:
        query = query.filter(time_filter)
    cursor_filter = capture_cursor_filter(
        model,
        kind_order=kind_order,
        before=before,
    )
    if cursor_filter is not None:
        query = query.filter(cursor_filter)
    return [
        row.id
        for row in query.order_by(model.id.desc()).limit(limit + 1).all()
    ]


def _archive_models(
    kind: str,
) -> tuple[type[GetUrl] | type[PostUrl], type[GetCapture] | type[PostCapture]]:
    if kind == "get":
        return GetUrl, GetCapture
    if kind == "post":
        return PostUrl, PostCapture
    raise ValueError(f"unsupported archive kind: {kind}")


def capture_cursor_filter(
    model: type[GetCapture] | type[PostCapture],
    *,
    kind_order: int,
    before: tuple[int, int, int] | None,
):
    if before is None:
        return None
    cursor_second, cursor_kind, cursor_id = before
    if cursor_second < _PROJECT_EPOCH_UNIX_SECOND:
        return sa.false()
    if cursor_second > _PROJECT_HORIZON_UNIX_SECOND:
        return None
    project_second = cursor_second - _PROJECT_EPOCH_UNIX_SECOND
    if kind_order == cursor_kind:
        return model.id < cursor_id
    boundary = capture_second_boundary(project_second)
    if kind_order > cursor_kind:
        return model.id < boundary
    if project_second == PROJECT_SECOND_MAX:
        return None
    return model.id < capture_second_boundary(project_second + 1)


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
        if start > _PROJECT_HORIZON_UNIX_SECOND:
            return sa.false()
        if start >= _PROJECT_EPOCH_UNIX_SECOND:
            conditions.append(
                model.id >= capture_second_boundary(start - _PROJECT_EPOCH_UNIX_SECOND)
            )
    if end is not None:
        if end < _PROJECT_EPOCH_UNIX_SECOND:
            return sa.false()
        if end < _PROJECT_HORIZON_UNIX_SECOND:
            conditions.append(
                model.id < capture_second_boundary(end - _PROJECT_EPOCH_UNIX_SECOND + 1)
            )
    if not conditions:
        return None
    return sa.and_(*conditions)


__all__ = [
    "ArchiveQueryError",
    "UrlIdentityCandidate",
    "capture_cursor_filter",
    "capture_filter_expression",
    "capture_selection_read_boundary",
    "history_capture_ids",
    "execution_selection",
    "post_urls_for_identity",
    "recent_execution_selections",
    "url_component_search",
    "url_identity_candidate_statement",
    "url_identity_candidates",
    "validate_archive_selection",
]
