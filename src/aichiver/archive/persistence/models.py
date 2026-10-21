"""Capture persistence values."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.db.models import GetCapture, PostCapture
from aichiver.db.enums import GetUrlErrorKind

_CAPTURE_MODELS = {"get": GetCapture, "post": PostCapture}


class CapturePersistenceError(RuntimeError):
    """A capture graph is incomplete."""


@dataclass(frozen=True, slots=True)
class CaptureWriteIntent:
    """Complete graph identity supplied to one Capture INSERT."""

    capture_kind: str
    url_id: int
    response_artifact_id: int | None
    content_type_code: int
    request_artifact_id: int | None = None
    http_status: int | None = None
    final_url_override: str | None = None
    error_kind: GetUrlErrorKind | None = None
    error_message: str | None = None
