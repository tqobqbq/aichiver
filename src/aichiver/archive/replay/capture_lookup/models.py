"""Replay graph values and domain errors."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.db.models import Artifact, GetCapture, GetUrl, PostCapture, PostUrl


class ReplayStorageError(RuntimeError):
    """A selected archive graph or its immutable payload is unavailable."""

class ReplayGraphError(ReplayStorageError):
    """The nearest Capture exists but its required graph is incomplete."""

@dataclass(frozen=True, slots=True)
class ReplaySelection:
    kind: str
    capture: GetCapture | PostCapture
    url: GetUrl | PostUrl
    artifact: Artifact | None
    original_url: str
    capture_second: int
    response_content_type: str
    # Only nearest replay performs boundary probes. History/direct-ID callers
    # leave this unset instead of pretending a page size is a probe count.
    probe_candidate_count: int | None = None
    request_artifact: Artifact | None = None
    request_content_type: str | None = None
    response_content_encoding: str | None = None
