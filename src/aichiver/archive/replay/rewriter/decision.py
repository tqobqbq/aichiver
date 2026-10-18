"""Content-type decision for byte-preserving offline replay."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.http_content_type import split_persisted_content_type_identity


@dataclass(frozen=True, slots=True)
class ReplayRewriteDecision:
    mode: str
    boundary_framed: bool = False


def decide_replay_rewrite(content_type: str) -> ReplayRewriteDecision:
    boundaryless, boundary_framed = split_persisted_content_type_identity(content_type)
    media_type = boundaryless.split(";", 1)[0]
    if boundary_framed or media_type.startswith("multipart/"):
        return ReplayRewriteDecision("pass_through", boundary_framed=boundary_framed)
    if "html" in media_type:
        return ReplayRewriteDecision("html")
    if "css" in media_type:
        return ReplayRewriteDecision("css")
    return ReplayRewriteDecision("pass_through")
