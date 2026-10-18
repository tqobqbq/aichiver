from __future__ import annotations

import pytest

from aichiver.archive.replay.rewriter.decision import decide_replay_rewrite


def test_decision_is_content_type_aware() -> None:
    assert decide_replay_rewrite("text/html; charset=utf-8").mode == "html"
    assert decide_replay_rewrite("text/css").mode == "css"
    assert decide_replay_rewrite("image/png").mode == "pass_through"


@pytest.mark.parametrize(
    "content_type",
    [
        "multipart/x-html-stream",
        'multipart/css; profile="stream"',
    ],
)
def test_decision_never_rewrites_multipart(content_type: str) -> None:
    decision = decide_replay_rewrite(
        content_type,
    )

    assert decision.mode == "pass_through"


@pytest.mark.parametrize(
    "content_type",
    [
        "text/html; charset=utf-8; boundary",
        "text/css; boundary",
        "application/javascript; boundary",
        "multipart/mixed; boundary",
    ],
)
def test_persisted_boundary_marker_forces_byte_exact_pass_through(
    content_type: str,
) -> None:
    decision = decide_replay_rewrite(
        content_type,
    )

    assert decision.mode == "pass_through"
    assert decision.boundary_framed is True


@pytest.mark.parametrize("content_type", [None, "", "; charset=utf-8", "text/html; boundary=x"])
def test_invalid_persisted_content_type_is_not_guessed(content_type) -> None:
    with pytest.raises(ValueError):
        decide_replay_rewrite(content_type)
