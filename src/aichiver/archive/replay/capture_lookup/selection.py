"""Verified Capture selection and retained payload reads."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select, union_all
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Subquery

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.persistence.graph import (
    CAPTURE_MODELS, CaptureGraph, load_capture_graphs, validate_capture_graph,
)
from aichiver.artifact_identity import artifact_content_key
from aichiver.capture_identity import capture_finished_at, capture_second_boundary
from aichiver.db.models import Artifact, FullDomain, GetCapture, GetUrl, PostCapture, PostUrl
from aichiver.db.url_persistence import find_get_url_by_identity, find_post_url_by_identity
from aichiver.http_content_encoding import decode_http_body
from aichiver.http_content_type import split_response_content_type_identity
from aichiver.request_identity import NormalizedRequestIdentity
from aichiver.time import PROJECT_EPOCH_UNIX_SECOND, PROJECT_HORIZON_UNIX_SECOND, unix_seconds
from aichiver.url_identity import url_identity


class ReplayStorageError(RuntimeError):
    """A selected archive graph or its immutable payload is unavailable."""


class ReplayGraphError(ReplayStorageError):
    """The nearest Capture exists but its required graph is incomplete."""


@dataclass(frozen=True, slots=True)
class ReplaySelection:
    kind: str
    capture: GetCapture | PostCapture
    url: GetUrl | PostUrl
    artifact: Artifact | None
    original_url: str
    capture_second: int
    response_content_type: str
    request_artifact: Artifact | None = None
    request_content_type: str | None = None
    response_content_encoding: str | None = None


def capture_selection(
    db: Session, *, capture_kind: str, capture_id: int,
) -> ReplaySelection | None:
    """Load and verify one complete Capture graph by its durable identity."""
    return _load_selections(db, capture_kind, [capture_id]).get(capture_id)


def capture_selections(
    db: Session, *, capture_kind: str, capture_ids: Iterable[int],
) -> list[ReplaySelection]:
    """Load a caller-ordered set, rejecting missing or incomplete graphs."""
    ids = list(capture_ids)
    if not ids:
        return []
    by_id = _load_selections(db, capture_kind, ids)
    if any(capture_id not in by_id for capture_id in ids):
        raise ReplayGraphError(
            f"one or more requested {capture_kind} capture graphs are incomplete"
        )
    return [by_id[capture_id] for capture_id in ids]


def _load_selections(
    db: Session, kind: str, capture_ids: list[int],
) -> dict[int, ReplaySelection]:
    model = CAPTURE_MODELS[kind][0]
    selected_ids = (
        select(model.id.label("capture_id"))
        .where(model.id.in_(capture_ids))
        .subquery(f"selected_{kind}_captures")
    )
    return {
        int(graph.capture.id): _selection_from_graph(graph, expected_url=None)
        for graph in load_capture_graphs(db, kind, selected_ids)
    }


def latest_capture_selection(
    db: Session, *, capture_kind: str, url_id: int,
    request_artifact_id: int | None = None,
) -> ReplaySelection | None:
    """Read the latest request-specific Capture and its graph in one statement."""
    model = CAPTURE_MODELS[capture_kind][0]
    predicates = (model.url_id == url_id,)
    if capture_kind == "post":
        predicates += (PostCapture.request_artifact_id == request_artifact_id,)
    graphs = load_capture_graphs(db, capture_kind, _candidate_ids(model, predicates, None))
    return _selection_from_graph(graphs[0], expected_url=None) if graphs else None


def nearest_get_capture(db: Session, url: str, target_second: int) -> ReplaySelection | None:
    identity = url_identity(url)
    url_row = find_get_url_by_identity(db, identity)
    if url_row is None:
        return None
    candidate_ids = _candidate_ids(
        GetCapture, (GetCapture.url_id == int(url_row.id),), target_second,
    )
    selected = _select_nearest_graph(load_capture_graphs(db, "get", candidate_ids), target_second)
    return (
        _selection_from_graph(selected, expected_url=identity.canonical_url)
        if selected is not None else None
    )


def nearest_post_capture(
    db: Session, url: str, request: NormalizedRequestIdentity, target_second: int,
) -> ReplaySelection | None:
    identity = url_identity(url)
    url_row = find_post_url_by_identity(db, identity, request.content_type)
    if url_row is None:
        return None
    request_artifact = _exact_request_artifact(db, request.body)
    if request_artifact is None:
        return None
    candidate_ids = _candidate_ids(
        PostCapture,
        (PostCapture.request_artifact_id == int(request_artifact.id),
         PostCapture.url_id == int(url_row.id)),
        target_second,
    )
    selected = _select_nearest_graph(load_capture_graphs(db, "post", candidate_ids), target_second)
    return (
        _selection_from_graph(selected, expected_url=identity.canonical_url)
        if selected is not None else None
    )


def domain_capture_ids(
    db: Session, *, capture_kind: str, apex_domain_id: int,
    max_capture_id: int | None, limit: int,
) -> list[int]:
    """Read newest-first domain candidates without inspecting unselected graphs."""
    capture, url = CAPTURE_MODELS[capture_kind]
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
    if target_second is None or target_second > PROJECT_HORIZON_UNIX_SECOND:
        return (
            select(model.id.label("capture_id"))
            .where(*identity_predicates)
            .order_by(model.id.desc())
            .limit(1)
            .subquery("latest_capture")
        )
    if target_second < PROJECT_EPOCH_UNIX_SECOND:
        return (
            select(model.id.label("capture_id"))
            .where(*identity_predicates)
            .order_by(model.id.asc())
            .limit(1)
            .subquery("earliest_capture")
        )
    boundary = capture_second_boundary(target_second - PROJECT_EPOCH_UNIX_SECOND)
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


def _select_nearest_graph(candidates: list[CaptureGraph], target_second: int) -> CaptureGraph | None:
    def nearest_key(graph: CaptureGraph) -> tuple[int, int]:
        second = unix_seconds(capture_finished_at(graph.capture.id))
        return abs(second - target_second), second

    return min(candidates, key=nearest_key, default=None)


def _selection_from_graph(graph: CaptureGraph, *, expected_url: str | None) -> ReplaySelection:
    try:
        original_url, second = validate_capture_graph(graph, expected_url=expected_url)
        content_type, content_encoding = split_response_content_type_identity(graph.response_content_type_name)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ReplayGraphError(
            f"archived {graph.kind} capture {getattr(graph.capture, 'id', '?')} graph is invalid"
        ) from exc
    return ReplaySelection(
        kind=graph.kind,
        capture=graph.capture,
        url=graph.url,
        artifact=graph.response_artifact,
        original_url=original_url,
        capture_second=second,
        response_content_type=content_type,
        response_content_encoding=content_encoding,
        request_artifact=graph.request_artifact,
        request_content_type=graph.request_content_type_name,
    )


def read_artifact_bytes(artifact: Artifact, *, storage: LocalArtifactStorage) -> bytes:
    """Read and verify one retained entity, without content decoding."""
    try:
        payload = storage.get_bytes(artifact.id, artifact.size_bytes)
    except OSError as exc:
        raise ReplayStorageError(f"artifact {artifact.id} payload is unavailable") from exc
    if artifact_content_key(payload) != artifact.content_key:
        raise ReplayStorageError(f"artifact {artifact.id} payload digest is invalid")
    return payload


def read_selection_bytes(selection: ReplaySelection, *, storage: LocalArtifactStorage) -> bytes:
    """Read and verify the exact retained entity, without content decoding."""
    if selection.artifact is None:
        raise ReplayStorageError("this failed capture received no response body")
    return read_artifact_bytes(selection.artifact, storage=storage)


def read_decoded_selection_bytes(selection: ReplaySelection, *, storage: LocalArtifactStorage) -> bytes:
    """Decode verified entity bytes for parsing; leave retained bytes untouched."""
    return decode_http_body(
        read_selection_bytes(selection, storage=storage), selection.response_content_encoding,
    )


def response_status(selection: ReplaySelection) -> int:
    value = selection.capture.http_status
    return 200 if value is None else value
