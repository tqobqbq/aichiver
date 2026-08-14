from __future__ import annotations

import re
from typing import TypeAlias

from sqlalchemy.orm import Session

from webarchiver.db.models import Artifact, ContentTypeCode, GetCapture, GetUrl, PostCapture, PostUrl
from webarchiver.http_content_type import split_persisted_content_type_identity
from webarchiver.replay.render_context import RenderContext, RenderContextArtifactMissing, RenderContextNotFound
from webarchiver.storage.factory import build_artifact_storage

RenderContextBuildResult: TypeAlias = RenderContext | RenderContextNotFound | RenderContextArtifactMissing

_META_CHARSET_RE = re.compile(
    rb"""<meta[^>]+charset\s*=\s*["']?([A-Za-z0-9_\-:.]+)""",
    re.IGNORECASE,
)
_CONTENT_TYPE_CHARSET_RE = re.compile(rb"charset\s*=\s*([A-Za-z0-9_\-:.]+)", re.IGNORECASE)
_FALLBACK_ENCODINGS: tuple[str, ...] = ("utf-8", "shift_jis", "euc_jp", "gb18030", "cp1252")
_TEXTUAL_CONTENT_TYPE_PREFIXES: tuple[str, ...] = (
    "text/",
    "application/json",
    "application/xml",
    "application/xhtml+xml",
    "application/javascript",
    "application/x-javascript",
    "application/ld+json",
    "application/rss+xml",
    "application/atom+xml",
    "image/svg+xml",
)


def build_render_context(
    db: Session,
    capture_id: int,
    capture_kind: str = "get",
) -> RenderContextBuildResult:
    normalized_kind = capture_kind.strip().lower()
    if normalized_kind == "get":
        capture_model = GetCapture
        url_model = GetUrl
        artifact_attr = "artifact_id"
    elif normalized_kind == "post":
        capture_model = PostCapture
        url_model = PostUrl
        artifact_attr = "response_artifact_id"
    else:
        raise ValueError(f"unsupported capture kind: {capture_kind}")

    provenance_label = f"render_view[{normalized_kind}]"
    capture = (
        db.query(capture_model)
        .filter(capture_model.id == capture_id, capture_model.is_deleted.is_(False))
        .one_or_none()
    )
    if capture is None:
        return RenderContextNotFound(kind="capture_not_found", message="Capture not found.")
    url = (
        db.query(url_model)
        .filter(url_model.id == capture.url_id, url_model.is_deleted.is_(False))
        .one_or_none()
    )
    if url is None:
        return RenderContextNotFound(kind="capture_not_found", message="Capture URL not found.")

    artifact_id = getattr(capture, artifact_attr, None)
    artifact = None
    if artifact_id is not None:
        artifact = db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
    if artifact is None:
        return RenderContextArtifactMissing(message="Artifact not found.", provenance_label=provenance_label)

    try:
        raw = _read_artifact_bytes(artifact.storage_path)
    except FileNotFoundError:
        return RenderContextArtifactMissing(
            message=f"Artifact path not found: {artifact.storage_path}",
            provenance_label=provenance_label,
        )

    content_type = _resolve_content_type(db, capture=capture, artifact=artifact)
    boundary_framed = _is_boundary_framed_content_type(content_type)
    if boundary_framed:
        # Framed payloads are canonical byte streams, even when their media
        # type contains "html", "css", or "javascript".  Looking through the
        # framing would misclassify part bytes as the top-level entity.
        decoded, decode_ok, decode_error = None, False, None
    else:
        decoded, decode_ok, decode_error = _decode_with_charset_detection(
            raw,
            content_type=content_type,
        )

    return RenderContext(
        capture_id=capture.id,
        capture_kind=normalized_kind,
        final_url=capture.final_url_override or url.original_url,
        artifact_id=artifact.id,
        artifact_storage_path=artifact.storage_path,
        artifact_content_type=content_type,
        boundary_framed=boundary_framed,
        decoded_html_or_text=decoded,
        decode_ok=decode_ok,
        decode_error_summary=decode_error,
        is_html_like=_is_html_like(content_type=content_type, decoded_text=decoded),
        finished_at_iso=capture.finished_at.isoformat() if capture.finished_at else None,
        # A POST body does not prove cookies, login state, or a browser session were reused.
        session_reuse_flag=False,
        provenance_label=provenance_label,
    )


def _looks_textual(content_type: str | None) -> bool:
    if not content_type:
        return False
    normalized = content_type.split(";", 1)[0].strip().lower()
    return any(normalized.startswith(prefix) for prefix in _TEXTUAL_CONTENT_TYPE_PREFIXES)


def _decode_with_charset_detection(
    raw: bytes,
    *,
    content_type: str | None,
) -> tuple[str | None, bool, str | None]:
    """Decode raw bytes by trying, in order: header charset, HTML meta charset,
    a small fixed fallback set. For non-textual content types we only attempt
    strict UTF-8 — keeping the older binary-content behavior intact."""
    if not _looks_textual(content_type):
        try:
            return raw.decode("utf-8"), True, None
        except UnicodeDecodeError:
            return None, False, "utf-8 decode failed"

    candidates: list[str] = []
    header_cs = _charset_from_content_type(content_type)
    if header_cs:
        candidates.append(header_cs)
    meta_cs = _charset_from_html_meta(raw[:4096])
    if meta_cs and meta_cs.lower() not in {c.lower() for c in candidates}:
        candidates.append(meta_cs)
    for fb in _FALLBACK_ENCODINGS:
        if fb.lower() not in {c.lower() for c in candidates}:
            candidates.append(fb)

    for cs in candidates:
        try:
            return raw.decode(cs), True, None
        except (UnicodeDecodeError, LookupError):
            continue
    # Preserve the historical error summary so observability/tests can match it.
    return None, False, "utf-8 decode failed"


def _charset_from_content_type(content_type: str | None) -> str | None:
    if not content_type:
        return None
    match = _CONTENT_TYPE_CHARSET_RE.search(content_type.encode("ascii", errors="ignore"))
    if not match:
        return None
    return match.group(1).decode("ascii", errors="ignore")


def _charset_from_html_meta(head_bytes: bytes) -> str | None:
    match = _META_CHARSET_RE.search(head_bytes)
    if not match:
        return None
    return match.group(1).decode("ascii", errors="ignore")



def _read_artifact_bytes(storage_key: str) -> bytes:
    storage = build_artifact_storage()

    get_bytes = getattr(storage, "get_bytes", None)
    if callable(get_bytes):
        return get_bytes(storage_key)

    raise RuntimeError(f"Artifact storage backend must implement get_bytes(): {type(storage).__name__}")


def _resolve_content_type(db: Session, *, capture: object, artifact: Artifact) -> str | None:
    _ = artifact
    content_type = _lookup_content_type_name(db, getattr(capture, "content_type_code", None))
    if content_type is not None:
        return content_type
    headers = getattr(capture, "response_headers_json", None)
    if isinstance(headers, dict):
        for key, value in headers.items():
            if isinstance(key, str) and key.lower() == "content-type":
                return _normalize_content_type_name(value)
    return None


def _lookup_content_type_name(db: Session, code_id: int | None) -> str | None:
    if code_id is None:
        return None

    row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
    if row is None:
        return None

    return _normalize_content_type_name(getattr(row, "name", None))


def _normalize_content_type_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None

    normalized = value.strip().lower()
    return normalized or None


def _is_boundary_framed_content_type(content_type: str | None) -> bool:
    try:
        _boundaryless, boundary_framed = split_persisted_content_type_identity(
            content_type
        )
    except ValueError:
        return False
    return boundary_framed


def _is_html_like(*, content_type: str | None, decoded_text: str | None) -> bool:
    if decoded_text is None:
        return False
    if content_type and "html" in content_type:
        return True

    snippet = decoded_text.lstrip().lower()
    return snippet.startswith("<!doctype html") or snippet.startswith("<html")
