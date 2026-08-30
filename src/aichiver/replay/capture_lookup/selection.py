"""Public replay selection and payload read operations."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import islice

from sqlalchemy import select
from sqlalchemy.orm import Session

from aichiver.artifact_identity import artifact_content_key
from aichiver.db.models import FullDomain, GetCapture, GetUrl, PostCapture, PostUrl
from aichiver.request_identity import NormalizedRequestIdentity
from aichiver.storage.factory import build_artifact_storage
from aichiver.storage.artifacts import ArtifactByteStorage
from aichiver.storage.shared import find_get_url_by_identity, find_post_url_by_identity
from aichiver.url_identity import canonical_wire_url

from .graph import (
    _get_graphs,
    _post_graphs,
    _select_nearest_graph,
    _selection_from_graph,
)
from .models import (
    MAX_CAPTURE_SELECTION_BATCH_SIZE,
    ReplayGraphError,
    ReplaySelection,
    ReplayStorageError,
)
from .queries import _candidate_ids, _exact_request_artifact
from .validation import (
    _validate_target_second,
    validate_capture_id,
    validate_integer_id,
)


def capture_selection(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> ReplaySelection | None:
    """Load and verify one complete Capture graph by its durable identity."""

    validate_capture_id(capture_id)
    if capture_kind == "get":
        ids = (
            select(GetCapture.id.label("capture_id"))
            .where(GetCapture.id == capture_id)
            .subquery("selected_get_capture")
        )
        graphs = _get_graphs(db, ids)
    elif capture_kind == "post":
        ids = (
            select(PostCapture.id.label("capture_id"))
            .where(PostCapture.id == capture_id)
            .subquery("selected_post_capture")
        )
        graphs = _post_graphs(db, ids)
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

    raw_ids = list(islice(capture_ids, MAX_CAPTURE_SELECTION_BATCH_SIZE + 1))
    if len(raw_ids) > MAX_CAPTURE_SELECTION_BATCH_SIZE:
        raise ValueError(
            "Capture selection batch exceeds "
            f"{MAX_CAPTURE_SELECTION_BATCH_SIZE} rows"
        )
    ids = [validate_capture_id(value) for value in raw_ids]
    if len(set(ids)) != len(ids):
        raise ValueError("Capture selection batch contains duplicate ids")
    if not ids:
        return []

    if capture_kind == "get":
        model = GetCapture
        graph_loader = _get_graphs
    elif capture_kind == "post":
        model = PostCapture
        graph_loader = _post_graphs
    else:
        raise ValueError("capture kind must be get or post")
    selected_ids = (
        select(model.id.label("capture_id"))
        .where(model.id.in_(ids))
        .subquery(f"selected_{capture_kind}_captures")
    )
    selections = [
        _selection_from_graph(graph, expected_url=None)
        for graph in graph_loader(db, selected_ids)
    ]
    by_id = {int(selection.capture.id): selection for selection in selections}
    if len(by_id) != len(ids) or any(capture_id not in by_id for capture_id in ids):
        raise ReplayGraphError(
            f"one or more requested {capture_kind} capture graphs are incomplete"
        )
    return [by_id[capture_id] for capture_id in ids]

def recent_capture_selections(
    db: Session,
    *,
    capture_kind: str,
    limit: int,
) -> list[ReplaySelection]:
    """Load a bounded, newest-first set of complete Capture graphs."""

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("capture selection limit must be a positive integer")
    if capture_kind == "get":
        ids = (
            select(GetCapture.id.label("capture_id"))
            .order_by(GetCapture.id.desc())
            .limit(limit)
            .subquery("recent_get_captures")
        )
        graphs = _get_graphs(db, ids)
    elif capture_kind == "post":
        ids = (
            select(PostCapture.id.label("capture_id"))
            .order_by(PostCapture.id.desc())
            .limit(limit)
            .subquery("recent_post_captures")
        )
        graphs = _post_graphs(db, ids)
    else:
        raise ValueError("capture kind must be get or post")
    selections = [
        _selection_from_graph(graph, expected_url=None)
        for graph in graphs
    ]
    return sorted(selections, key=lambda item: int(item.capture.id), reverse=True)

def domain_capture_selections(
    db: Session,
    *,
    capture_kind: str,
    apex_domain_id: int,
    max_capture_id: int | None,
    limit: int,
) -> list[ReplaySelection]:
    """Load one newest-first, graph-verified Capture page for an apex."""

    validate_integer_id(apex_domain_id, "apex domain id")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("capture selection limit must be a positive integer")
    if max_capture_id is not None and (
        isinstance(max_capture_id, bool)
        or not isinstance(max_capture_id, int)
        or max_capture_id < 0
    ):
        raise ValueError("maximum Capture id must be a non-negative integer")
    if capture_kind == "get":
        capture_model, url_model = GetCapture, GetUrl
    elif capture_kind == "post":
        capture_model, url_model = PostCapture, PostUrl
    else:
        raise ValueError("capture kind must be get or post")
    ids = (
        select(capture_model.id.label("capture_id"))
        .join(url_model, url_model.id == capture_model.url_id)
        .join(FullDomain, FullDomain.id == url_model.full_domain_id)
        .where(FullDomain.apex_domain_id == apex_domain_id)
    )
    if max_capture_id is not None:
        ids = ids.where(capture_model.id <= max_capture_id)
    capture_ids = (
        ids.order_by(capture_model.id.desc())
        .limit(limit)
        .subquery(f"domain_{capture_kind}_captures")
    )
    graphs = (
        _get_graphs(db, capture_ids)
        if capture_kind == "get"
        else _post_graphs(db, capture_ids)
    )
    return sorted(
        (
            _selection_from_graph(graph, expected_url=None)
            for graph in graphs
        ),
        key=lambda selection: int(selection.capture.id),
        reverse=True,
    )

def nearest_get_capture(
    db: Session,
    url: str,
    target_second: int | None,
) -> ReplaySelection | None:
    if target_second is not None:
        _validate_target_second(target_second)
    original_url = canonical_wire_url(url)
    url_row = find_get_url_by_identity(db, original_url)
    if url_row is None:
        return None
    candidate_ids = _candidate_ids(
        GetCapture,
        (GetCapture.url_id == int(url_row.id),),
        target_second,
    )
    graphs = _get_graphs(db, candidate_ids)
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
    original_url = canonical_wire_url(url)
    url_row = find_post_url_by_identity(db, original_url, request.content_type)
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
    graphs = _post_graphs(db, candidate_ids)
    selected = _select_nearest_graph(graphs, target_second)
    return (
        _selection_from_graph(
            selected,
            expected_url=original_url,
            probe_candidate_count=len(graphs),
            expected_request_artifact_id=int(request_artifact.id),
        )
        if selected is not None
        else None
    )

def read_selection_bytes(
    selection: ReplaySelection,
    *,
    storage: ArtifactByteStorage | None = None,
) -> bytes:
    try:
        reader = build_artifact_storage() if storage is None else storage
        payload = reader.get_bytes(selection.artifact.storage_path)
    except Exception as exc:
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload is unavailable"
        ) from exc
    if not isinstance(payload, bytes) or len(payload) != int(selection.artifact.size_bytes):
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload is corrupt"
        )
    if artifact_content_key(payload) != selection.artifact.content_key:
        raise ReplayStorageError(
            f"archived {selection.kind} capture {selection.capture.id} payload digest is invalid"
        )
    return payload

def response_content_type(selection: ReplaySelection) -> str:
    """Return the response codebook value loaded by the nearest graph query."""

    return selection.response_content_type

def response_status(selection: ReplaySelection) -> int:
    value = selection.capture.http_status
    return int(value) if isinstance(value, int) and 100 <= value <= 599 else 200
