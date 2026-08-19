from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from aichiver.application.archive.replay import ArchiveReplayService
from aichiver.replay.capture_lookup import ReplayGraphError, ReplayStorageError


def test_render_capture_verifies_graph_and_payload_before_decoding() -> None:
    db = MagicMock()
    selection = SimpleNamespace(kind="get")

    with (
        patch(
            "aichiver.application.archive.replay.capture_lookup.capture_selection",
            return_value=selection,
        ) as select_capture,
        patch(
            "aichiver.application.archive.replay.capture_lookup.read_selection_bytes",
            return_value=b"<html>capture\xff</html>",
        ) as read_payload,
    ):
        result = ArchiveReplayService().render_capture(
            db,
            capture_kind="get",
            capture_id=3,
        )

    assert result == "<html>capture\ufffd</html>"
    select_capture.assert_called_once_with(
        db,
        capture_kind="get",
        capture_id=3,
    )
    read_payload.assert_called_once_with(selection)
    db.get.assert_not_called()


def test_render_capture_rejects_unknown_kind_without_querying() -> None:
    db = MagicMock()

    with patch(
        "aichiver.application.archive.replay.capture_lookup.capture_selection"
    ) as select_capture:
        with pytest.raises(ValueError, match="capture_kind must be get or post"):
            ArchiveReplayService().render_capture(
                db,
                capture_kind="put",
                capture_id=3,
            )

    select_capture.assert_not_called()
    db.get.assert_not_called()


def test_render_capture_fails_closed_when_capture_is_missing() -> None:
    db = MagicMock()

    with patch(
        "aichiver.application.archive.replay.capture_lookup.capture_selection",
        return_value=None,
    ) as select_capture:
        with pytest.raises(LookupError, match="archive capture not found: post:3"):
            ArchiveReplayService().render_capture(
                db,
                capture_kind="post",
                capture_id=3,
            )

    select_capture.assert_called_once_with(
        db,
        capture_kind="post",
        capture_id=3,
    )
    db.get.assert_not_called()


def test_render_capture_maps_incomplete_graph_to_lookup_error() -> None:
    db = MagicMock()
    graph_error = ReplayGraphError("response Artifact is missing")

    with patch(
        "aichiver.application.archive.replay.capture_lookup.capture_selection",
        side_effect=graph_error,
    ):
        with pytest.raises(LookupError, match="graph is incomplete") as raised:
            ArchiveReplayService().render_capture(
                db,
                capture_kind="get",
                capture_id=3,
            )

    assert raised.value.__cause__ is graph_error


def test_render_capture_propagates_payload_verifier_error() -> None:
    db = MagicMock()
    selection = SimpleNamespace(kind="post")
    payload_error = ReplayStorageError("archived payload digest is invalid")

    with (
        patch(
            "aichiver.application.archive.replay.capture_lookup.capture_selection",
            return_value=selection,
        ),
        patch(
            "aichiver.application.archive.replay.capture_lookup.read_selection_bytes",
            side_effect=payload_error,
        ) as read_payload,
    ):
        with pytest.raises(ReplayStorageError) as raised:
            ArchiveReplayService().render_capture(
                db,
                capture_kind="post",
                capture_id=3,
            )

    assert raised.value is payload_error
    read_payload.assert_called_once_with(selection)
