from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aichiver.capture_identity import pack_capture_id
from aichiver.replay.capture_lookup import ReplaySelection
from aichiver.replay.capture_lookup import selection as capture_lookup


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
    monkeypatch.setattr(capture_lookup, "_get_graphs", graph_loader)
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
        "_get_graphs",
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


def test_capture_selections_rejects_unbounded_or_foreign_slot_inputs() -> None:
    oversized = [
        pack_capture_id(100, 0, duration_tick)
        for duration_tick in range(
            1,
            capture_lookup.MAX_CAPTURE_SELECTION_BATCH_SIZE + 2,
        )
    ]
    with pytest.raises(ValueError, match="exceeds"):
        capture_lookup.capture_selections(
            MagicMock(),
            capture_kind="get",
            capture_ids=oversized,
        )

    with pytest.raises(ValueError, match="generator slot"):
        capture_lookup.capture_selections(
            MagicMock(),
            capture_kind="get",
            capture_ids=[pack_capture_id(100, 1, 1)],
        )
