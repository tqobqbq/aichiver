from types import SimpleNamespace
from unittest.mock import (
    MagicMock,
    patch,
)

import pytest
from sqlalchemy.dialects import postgresql

from aichiver.replay import capture_lookup


def test_latest_get_capture_batch_is_one_bounded_lateral_graph_query() -> None:
    db = MagicMock()
    graph = SimpleNamespace()
    selection = SimpleNamespace(
        original_url="https://cdn.example.com/app.js",
    )

    with (
        patch(
            "aichiver.replay.capture_lookup.queries._get_graphs",
            return_value=[graph],
        ) as graph_loader,
        patch(
            "aichiver.replay.capture_lookup.queries._selection_from_graph",
            return_value=selection,
        ) as verifier,
    ):
        result = capture_lookup.latest_get_capture_selections(
            db,
            (
                "HTTPS://CDN.EXAMPLE.COM:443/app.js",
                "https://cdn.example.com/app.js",
                "https://static.example.com/style.css",
            ),
        )

    assert result == {"https://cdn.example.com/app.js": selection}
    graph_loader.assert_called_once()
    capture_ids = graph_loader.call_args.args[1]
    sql = str(capture_ids.element.compile(dialect=postgresql.dialect())).lower()
    assert "values" in sql
    assert "join lateral" in sql
    assert "order by get_captures.id desc" in sql
    assert "limit" in sql
    assert "get_urls.path_digest =" in sql
    assert "get_urls.path =" in sql
    verifier.assert_called_once_with(graph, expected_url=None)
    db.execute.assert_not_called()


def test_latest_get_capture_batch_rejects_inconsistent_verified_identity() -> None:
    with (
        patch(
            "aichiver.replay.capture_lookup.queries._get_graphs",
            return_value=[SimpleNamespace()],
        ),
        patch(
            "aichiver.replay.capture_lookup.queries._selection_from_graph",
            return_value=SimpleNamespace(
                original_url="https://other.example.com/app.js"
            ),
        ),
        pytest.raises(capture_lookup.ReplayGraphError, match="inconsistent graph"),
    ):
        capture_lookup.latest_get_capture_selections(
            MagicMock(),
            ("https://cdn.example.com/app.js",),
        )


def test_latest_get_capture_batch_has_a_hard_input_bound() -> None:
    urls = (
        f"https://asset-{index}.example.com/resource"
        for index in range(capture_lookup.MAX_GET_CAPTURE_IDENTITY_PROBES + 1)
    )
    with (
        patch("aichiver.replay.capture_lookup.queries._get_graphs") as graph_loader,
        pytest.raises(
            ValueError,
            match="identity batch exceeds",
        ),
    ):
        capture_lookup.latest_get_capture_selections(MagicMock(), urls)

    graph_loader.assert_not_called()
