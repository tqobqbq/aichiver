"""Bounded SQL queries used by replay selection."""

from __future__ import annotations

from sqlalchemy import select, union_all
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Subquery

from aichiver.artifact_identity import artifact_content_key
from aichiver.capture_identity import capture_second_boundary
from aichiver.db.models import Artifact, FullDomain, GetCapture, GetUrl, PostCapture, PostUrl
from aichiver.db.url_persistence import find_get_url_by_identity
from aichiver.time import PROJECT_EPOCH_UTC, PROJECT_SECOND_HORIZON_UTC, unix_seconds

_PROJECT_EPOCH_UNIX_SECOND = unix_seconds(PROJECT_EPOCH_UTC)
_PROJECT_HORIZON_UNIX_SECOND = unix_seconds(PROJECT_SECOND_HORIZON_UTC)


def get_url_rows(db: Session, url: str) -> tuple[GetUrl, ...]:
    row = find_get_url_by_identity(db, url)
    return () if row is None else (row,)


def domain_capture_ids(
    db: Session, *, capture_kind: str, apex_domain_id: int,
    max_capture_id: int | None, limit: int,
) -> list[int]:
    """Read newest-first domain candidates without inspecting unselected graphs."""
    capture, url = (GetCapture, GetUrl) if capture_kind == "get" else (PostCapture, PostUrl)
    statement = (
        select(capture.id)
        .join(url, url.id == capture.url_id)
        .join(FullDomain, FullDomain.id == url.full_domain_id)
        .where(FullDomain.apex_domain_id == apex_domain_id)
    )
    if max_capture_id is not None:
        statement = statement.where(capture.id <= max_capture_id)
    return list(db.scalars(statement.order_by(capture.id.desc()).limit(limit)))


def _exact_request_artifact(db: Session, body: bytes) -> Artifact | None:
    return (
        db.query(Artifact)
        .filter(Artifact.content_key == artifact_content_key(body))
        .one_or_none()
    )

def _candidate_ids(
    model: type[GetCapture] | type[PostCapture],
    identity_predicates: tuple[ColumnElement[bool], ...],
    target_second: int | None,
) -> Subquery:
    """Build one/two bounded index probes, to be outer-joined in one statement."""

    if target_second is None:
        return (
            select(model.id.label("capture_id"))
            .where(*identity_predicates)
            .order_by(model.id.desc())
            .limit(1)
            .subquery("latest_capture")
        )

    if target_second < _PROJECT_EPOCH_UNIX_SECOND:
        return (
            select(model.id.label("capture_id"))
            .where(*identity_predicates)
            .order_by(model.id.asc())
            .limit(1)
            .subquery("earliest_capture")
        )
    if target_second > _PROJECT_HORIZON_UNIX_SECOND:
        return (
            select(model.id.label("capture_id"))
            .where(*identity_predicates)
            .order_by(model.id.desc())
            .limit(1)
            .subquery("latest_capture")
        )

    project_second = target_second - _PROJECT_EPOCH_UNIX_SECOND
    boundary = capture_second_boundary(project_second)
    left = (
        select(model.id.label("capture_id"))
        .where(*identity_predicates, model.id < boundary)
        .order_by(model.id.desc())
        .limit(1)
    )
    right = (
        select(model.id.label("capture_id"))
        .where(*identity_predicates, model.id >= boundary)
        .order_by(model.id.asc())
        .limit(1)
    )
    return union_all(left, right).subquery("nearest_capture_candidates")
