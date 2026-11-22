from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aichiver.capture_identity import pack_capture_id
from aichiver.archive.persistence.graph import CaptureGraph
from aichiver.archive.replay.capture_lookup import ReplaySelection
from aichiver.archive.replay.capture_lookup import selection as capture_lookup
from aichiver.db.models import GetCapture


def _selection(capture_id: int) -> ReplaySelection:
    return ReplaySelection(
        kind="get",
        capture=SimpleNamespace(id=capture_id),
        url=SimpleNamespace(),
        artifact=SimpleNamespace(),
        original_url="https://example.com/",
        capture_second=0,
        response_content_type="text/html",
    )


def test_capture_selections_loads_one_graph_batch_and_preserves_caller_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    older_id = pack_capture_id(100, 0, 1)
    newer_id = pack_capture_id(101, 0, 1)
    graphs = [
        SimpleNamespace(capture=SimpleNamespace(id=older_id)),
        SimpleNamespace(capture=SimpleNamespace(id=newer_id)),
    ]
    graph_loader = MagicMock(return_value=graphs)
    monkeypatch.setattr(capture_lookup, "load_capture_graphs", graph_loader)
    monkeypatch.setattr(
        capture_lookup,
        "_selection_from_graph",
        lambda graph, **_: _selection(int(graph.capture.id)),
    )

    result = capture_lookup.capture_selections(
        MagicMock(),
        capture_kind="get",
        capture_ids=[newer_id, older_id],
    )

    assert [int(selection.capture.id) for selection in result] == [
        newer_id,
        older_id,
    ]
    graph_loader.assert_called_once()


def test_capture_selections_fails_closed_when_a_requested_row_disappears(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_id = pack_capture_id(100, 0, 1)
    second_id = pack_capture_id(101, 0, 1)
    monkeypatch.setattr(
        capture_lookup,
        "load_capture_graphs",
        MagicMock(
            return_value=[SimpleNamespace(capture=SimpleNamespace(id=first_id))]
        ),
    )
    monkeypatch.setattr(
        capture_lookup,
        "_selection_from_graph",
        lambda graph, **_: _selection(int(graph.capture.id)),
    )

    with pytest.raises(capture_lookup.ReplayGraphError, match="incomplete"):
        capture_lookup.capture_selections(
            MagicMock(),
            capture_kind="get",
            capture_ids=[first_id, second_id],
        )


def test_capture_selection_returns_none_only_for_a_missing_graph(monkeypatch) -> None:
    loader = MagicMock(return_value=[])
    monkeypatch.setattr(capture_lookup, "load_capture_graphs", loader)
    assert capture_lookup.capture_selection(MagicMock(), capture_kind="get", capture_id=7) is None
    loader.assert_called_once()


@pytest.mark.parametrize("batch", [False, True])
def test_capture_selections_checks_the_loaded_capture_layout(monkeypatch, batch) -> None:
    capture_id = pack_capture_id(100, 1, 1)
    graph = CaptureGraph(
        kind="get", capture=GetCapture(id=capture_id), url=None,
        full_domain_id=None, subdomain=None, apex_domain_id=None, apex_hostname=None,
        response_artifact=None, response_written_bytes=None,
        response_content_type_name=None,
    )
    monkeypatch.setattr(capture_lookup, "load_capture_graphs", lambda *_args: [graph])

    with pytest.raises(capture_lookup.ReplayGraphError) as rejected:
        if batch:
            capture_lookup.capture_selections(
                MagicMock(), capture_kind="get", capture_ids=[capture_id],
            )
        else:
            capture_lookup.capture_selection(
                MagicMock(), capture_kind="get", capture_id=capture_id,
            )
    assert "generator slot" in str(rejected.value.__cause__)
