"""Content-type decision for byte-preserving offline replay."""

from __future__ import annotations

from dataclasses import dataclass
from email.message import Message

from aichiver.http_content_type import normalize_content_type_header


@dataclass(frozen=True, slots=True)
class ReplayRewriteDecision:
    mode: str
    boundary_framed: bool = False


def decide_replay_rewrite(content_type: str) -> ReplayRewriteDecision:
    normalized = normalize_content_type_header(content_type)
    if normalized is None:
        raise ValueError("response Content-Type must not be empty")
    message = Message()
    message["content-type"] = normalized
    boundary_framed = message.get_param("boundary") is not None
    media_type = normalized.split(";", 1)[0]
    if boundary_framed or media_type.startswith("multipart/"):
        return ReplayRewriteDecision("pass_through", boundary_framed=boundary_framed)
    if "html" in media_type:
        return ReplayRewriteDecision("html")
    if "css" in media_type:
        return ReplayRewriteDecision("css")
    return ReplayRewriteDecision("pass_through")
