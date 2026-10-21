"""Public replay selection and payload read operations."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.artifact_identity import artifact_content_key
from aichiver.http_content_encoding import decode_http_body
from aichiver.db.models import GetCapture, PostCapture
from aichiver.request_identity import NormalizedRequestIdentity
from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.db.url_persistence import find_get_url_by_identity, find_post_url_by_identity
from aichiver.url_identity import url_identity

from aichiver.archive.persistence.graph import load_capture_graphs

from .graph import (
    _select_nearest_graph,
    _selection_from_graph,
)
from .models import (
    ReplayGraphError,
    ReplaySelection,
    ReplayStorageError,
)
from .queries import _candidate_ids, _exact_request_artifact
from .validation import (
    _validate_target_second,
)


def capture_selection(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> ReplaySelection | None:
    """Load and verify one complete Capture graph by its durable identity."""

    if capture_kind == "get":
        ids = (
            select(GetCapture.id.label("capture_id"))
            .where(GetCapture.id == capture_id)
            .subquery("selected_get_capture")
        )
        graphs = load_capture_graphs(db, "get", ids)
    elif capture_kind == "post":
        ids = (
            select(PostCapture.id.label("capture_id"))
            .where(PostCapture.id == capture_id)
            .subquery("selected_post_capture")
        )
        graphs = load_capture_graphs(db, "post", ids)
    else:
        raise ValueError("capture kind must be get or post")
    if not graphs:
        return None
    return _selection_from_graph(graphs[0], expected_url=None)

def capture_selections(
    db: Session,
    *,
    capture_kind: str,
    capture_ids: Iterable[int],
) -> list[ReplaySelection]:
    """Load a small, caller-ordered set of complete Capture graphs.

    This is the batch counterpart to :func:`capture_selection` for bounded
    public list views.  Every requested identity must still exist and verify;
    a missing row is treated as an incomplete graph so callers never publish
    a partially verified page.
    """

    ids = list(capture_ids)
    if not ids:
        return []

    if capture_kind == "get":
        model = GetCapture
    elif capture_kind == "post":
        model = PostCapture
    else:
        raise ValueError("capture kind must be get or post")
    selected_ids = (
        select(model.id.label("capture_id"))
        .where(model.id.in_(ids))
        .subquery(f"selected_{capture_kind}_captures")
    )
    selections = [
        _selection_from_graph(graph, expected_url=None)
        for graph in load_capture_graphs(db, capture_kind, selected_ids)
    ]
    by_id = {int(selection.capture.id): selection for selection in selections}
    if any(capture_id not in by_id for capture_id in ids):
        raise ReplayGraphError(
            f"one or more requested {capture_kind} capture graphs are incomplete"
        )
    return [by_id[capture_id] for capture_id in ids]

def latest_capture_selection(
    db: Session, *, capture_kind: str, url_id: int,
    request_artifact_id: int | None = None,
) -> ReplaySelection | None:
    """Read the latest request-specific Capture and its graph in one statement."""
    model = GetCapture if capture_kind == "get" else PostCapture
    predicates = (model.url_id == url_id,)
    if capture_kind == "post":
        predicates += (PostCapture.request_artifact_id == request_artifact_id,)
    ids = _candidate_ids(model, predicates, None)
    graphs = load_capture_graphs(db, capture_kind, ids)
    return _selection_from_graph(graphs[0], expected_url=None) if graphs else None


def nearest_get_capture(
    db: Session,
    url: str,
    target_second: int | None,
) -> ReplaySelection | None:
    if target_second is not None:
        _validate_target_second(target_second)
    identity = url_identity(url)
    original_url = identity.canonical_url
    url_row = find_get_url_by_identity(db, identity)
    if url_row is None:
        return None
    candidate_ids = _candidate_ids(
        GetCapture,
        (GetCapture.url_id == int(url_row.id),),
        target_second,
    )
    graphs = load_capture_graphs(db, "get", candidate_ids)
    selected = _select_nearest_graph(graphs, target_second)
    return (
        _selection_from_graph(
            selected,
            expected_url=original_url,
            probe_candidate_count=len(graphs),
        )
        if selected is not None
        else None
    )

def nearest_post_capture(
    db: Session,
    url: str,
    request: NormalizedRequestIdentity,
    target_second: int,
) -> ReplaySelection | None:
    _validate_target_second(target_second)
    identity = url_identity(url)
    original_url = identity.canonical_url
    url_row = find_post_url_by_identity(db, identity, request.content_type)
    if url_row is None:
        return None
    request_artifact = _exact_request_artifact(db, request.body)
    if request_artifact is None:
        return None
    candidate_ids = _candidate_ids(
        PostCapture,
        (
            PostCapture.request_artifact_id == int(request_artifact.id),
            PostCapture.url_id == int(url_row.id),
        ),
        target_second,
    )
    graphs = load_capture_graphs(db, "post", candidate_ids)
    selected = _select_nearest_graph(graphs, target_second)
    return (
        _selection_from_graph(
            selected,
            expected_url=original_url,
            probe_candidate_count=len(graphs),
        )
        if selected is not None
        else None
    )

def read_selection_bytes(selection: ReplaySelection, *, storage: LocalArtifactStorage) -> bytes:
    """Read and verify the exact retained entity, without content decoding."""
    if selection.artifact is None:
        raise ReplayStorageError("this failed capture received no response body")
    try:
        payload = storage.get_bytes(selection.artifact.id, selection.artifact.size_bytes)
    except OSError as exc:
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload is unavailable"
        ) from exc
    if artifact_content_key(payload) != selection.artifact.content_key:
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload digest is invalid"
        )
    return payload


def read_decoded_selection_bytes(selection: ReplaySelection, *, storage: LocalArtifactStorage) -> bytes:
    """Decode verified entity bytes for parsing; leave retained bytes untouched."""
    return decode_http_body(
        read_selection_bytes(selection, storage=storage), selection.response_content_encoding,
    )

def response_status(selection: ReplaySelection) -> int:
    value = selection.capture.http_status
    return 200 if value is None else value
