from __future__ import annotations

import pytest

from aichiver.archive.replay.rewriter.decision import decide_replay_rewrite
from aichiver.db.enums import UrlKind


@pytest.mark.parametrize("content_type, mode", [
    ("text/html; charset=utf-8", "html"),
    ("application/xhtml+xml", "html"),
    ("text/css", "css"),
    ("text/javascript", "js"),
    ("application/javascript", "js"),
    ("application/x-javascript", "js"),
    ("application/ecmascript", "js"),
    ("text/ecmascript", "js"),
    ("image/png", "pass_through"),
    ("application/vnd.ms-htmlhelp", "pass_through"),
    ("text/x-server-parsed-html", "pass_through"),
    ("application/vnd.wap.xhtml+xml", "pass_through"),
    ("text/x-scss", "pass_through"),
    ("text/x-javascript", "pass_through"),
])
def test_decision_uses_exact_media_types(content_type, mode) -> None:
    assert decide_replay_rewrite(content_type) == mode


@pytest.mark.parametrize("content_type", [
    "application/octet-stream", "unknown/unknown", "*/*", "text/html",
])
def test_persisted_page_kind_selects_html(content_type) -> None:
    assert decide_replay_rewrite(content_type, url_kind=UrlKind.PAGE) == "html"


@pytest.mark.parametrize("kind", [UrlKind.RESOURCE, UrlKind.ATTACHMENT])
@pytest.mark.parametrize("content_type", ["text/html", "application/octet-stream"])
def test_explicit_non_page_kind_does_not_select_html(kind, content_type) -> None:
    assert decide_replay_rewrite(content_type, url_kind=kind) == "pass_through"


@pytest.mark.parametrize("content_type", [
    "multipart/x-html-stream",
    'multipart/css; profile="stream"',
    "text/html; charset=utf-8; boundary=source",
    "text/css; boundary=source",
    "application/javascript; boundary=source",
    "application/x-javascript; boundary=source",
    "multipart/mixed; boundary=source",
])
@pytest.mark.parametrize("kind", [None, UrlKind.PAGE, UrlKind.RESOURCE])
def test_boundary_framing_forces_byte_exact_pass_through(content_type, kind) -> None:
    assert decide_replay_rewrite(content_type, url_kind=kind) == "pass_through"
