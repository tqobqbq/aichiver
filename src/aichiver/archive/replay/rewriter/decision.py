"""Content-type decision for byte-preserving offline replay."""

from __future__ import annotations

from email.message import Message
from typing import Literal

from aichiver.db.enums import UrlKind
from aichiver.http_content_type import JAVASCRIPT_MEDIA_TYPES, mime_essence
from aichiver.url_kinds import is_page_response


def decide_replay_rewrite(
    content_type: str, *, url_kind: UrlKind | str | None = None,
) -> Literal["html", "css", "js", "pass_through"]:
    """Choose a rewrite for validated archive metadata, never boundary framing."""
    message = Message()
    message["content-type"] = content_type
    media_type = mime_essence(content_type)
    if message.get_param("boundary") is not None or media_type.startswith("multipart/"):
        return "pass_through"
    if is_page_response(url_kind, media_type):
        return "html"
    if media_type == "text/css":
        return "css"
    if media_type in JAVASCRIPT_MEDIA_TYPES:
        return "js"
    return "pass_through"
