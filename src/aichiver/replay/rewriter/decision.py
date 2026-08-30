"""Content-type decision for byte-preserving offline replay."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.http_content_type import split_persisted_content_type_identity


@dataclass(frozen=True, slots=True)
class ReplayRewriteDecision:
    mode: str
    should_rewrite: bool
    reason: str
    boundary_framed: bool = False


def decide_replay_rewrite(
    content_type: str | None,
    *,
    decoded_text: str | None = None,
) -> ReplayRewriteDecision:
    normalized, boundary_framed = _normalized_content_type_identity(content_type)
    if boundary_framed:
        return ReplayRewriteDecision(
            mode="pass_through",
            should_rewrite=False,
            reason="boundary_framed_content_type",
            boundary_framed=True,
        )
    if normalized and normalized.startswith("multipart/"):
        return ReplayRewriteDecision(
            mode="pass_through",
            should_rewrite=False,
            reason="multipart_content_type",
        )
    if normalized and "html" in normalized:
        return ReplayRewriteDecision(
            mode="html",
            should_rewrite=True,
            reason="content_type_html",
        )
    if normalized and "css" in normalized:
        return ReplayRewriteDecision(
            mode="css",
            should_rewrite=True,
            reason="content_type_css",
        )
    if normalized is None and _looks_html_like(decoded_text):
        return ReplayRewriteDecision(
            mode="html",
            should_rewrite=True,
            reason="decoded_text_html_like",
        )
    return ReplayRewriteDecision(
        mode="pass_through",
        should_rewrite=False,
        reason="unsupported_content_type",
    )


def _normalized_content_type_identity(value: str | None) -> tuple[str | None, bool]:
    try:
        boundaryless, boundary_framed = split_persisted_content_type_identity(value)
    except ValueError:
        return _normalize_content_type(value), False
    return _normalize_content_type(boundaryless), boundary_framed


def _normalize_content_type(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.split(";", 1)[0].strip().lower()
    return normalized or None


def _looks_html_like(text: str | None) -> bool:
    if text is None:
        return False
    snippet = text.lstrip().lower()
    return snippet.startswith("<!doctype html") or snippet.startswith("<html")
