from __future__ import annotations

from dataclasses import dataclass


@dataclass(slots=True)
class RenderContext:
    capture_id: int
    capture_kind: str
    final_url: str | None
    artifact_id: int | None
    artifact_storage_path: str | None
    artifact_content_type: str | None
    boundary_framed: bool
    decoded_html_or_text: str | None
    decode_ok: bool
    decode_error_summary: str | None
    is_html_like: bool
    finished_at_iso: str | None
    session_reuse_flag: bool
    provenance_label: str


@dataclass(slots=True)
class RenderContextNotFound:
    kind: str
    message: str


@dataclass(slots=True)
class RenderContextArtifactMissing:
    message: str
    provenance_label: str


@dataclass(slots=True)
class RenderContextDecodeFallback:
    context: RenderContext
    preview_text: str


def render_context_message(result: object) -> str | None:
    message = getattr(result, "message", None)
    return message if isinstance(message, str) else None
