"""Turn the shared verified graph into replay selections."""

from aichiver.archive.persistence.graph import (
    CaptureGraph, load_capture_graphs, validate_capture_graph,
)
from .models import ReplayGraphError, ReplaySelection
from .validation import capture_second


def _get_graphs(db, capture_ids) -> list[CaptureGraph]:
    return load_capture_graphs(db, "get", capture_ids)


def _post_graphs(db, capture_ids) -> list[CaptureGraph]:
    return load_capture_graphs(db, "post", capture_ids)


def _select_nearest_graph(
    candidates: list[CaptureGraph],
    target_second: int | None,
) -> CaptureGraph | None:
    if not candidates:
        return None
    if target_second is None:
        return candidates[0]

    def nearest_key(graph: CaptureGraph) -> tuple[int, int]:
        second = capture_second(graph.capture)
        return abs(second - target_second), second

    return min(candidates, key=nearest_key)

def _selection_from_graph(
    graph: CaptureGraph,
    *,
    expected_url: str | None,
    probe_candidate_count: int | None = None,
    expected_request_artifact_id: int | None = None,
) -> ReplaySelection:
    try:
        original_url = validate_capture_graph(
            graph,
            expected_url=expected_url,
            expected_request_artifact_id=expected_request_artifact_id,
        )
        second = capture_second(graph.capture)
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
        response_content_type=graph.response_content_type_name.strip(),
        request_artifact=graph.request_artifact,
        request_content_type=(
            graph.request_content_type_name.strip()
            if graph.request_content_type_name is not None
            else None
        ),
        probe_candidate_count=probe_candidate_count,
    )
