"""Replay graph values and domain errors."""

from __future__ import annotations

from dataclasses import dataclass

from aichiver.db.models import Artifact, GetCapture, GetUrl, PostCapture, PostUrl

MAX_CAPTURE_SELECTION_BATCH_SIZE = 256
MAX_GET_CAPTURE_IDENTITY_PROBES = 256


class ReplayStorageError(RuntimeError):
    """A selected archive graph or its immutable payload is unavailable."""

class ReplayGraphError(ReplayStorageError):
    """The nearest Capture exists but its required graph is incomplete."""

@dataclass(frozen=True, slots=True)
class ReplaySelection:
    kind: str
    capture: GetCapture | PostCapture
    url: GetUrl | PostUrl
    artifact: Artifact
    original_url: str
    capture_second: int
    response_content_type: str
    # Only nearest replay performs boundary probes. History/direct-ID callers
    # leave this unset instead of pretending a page size is a probe count.
    probe_candidate_count: int | None = None
    request_artifact: Artifact | None = None
    request_content_type: str | None = None

@dataclass(frozen=True, slots=True)
class _ReplayGraph:
    kind: str
    capture: GetCapture | PostCapture
    url: GetUrl | PostUrl | None
    full_domain_id: int | None
    full_domain_apex_id: int | None
    subdomain: str | None
    apex_domain_id: int | None
    apex_hostname: str | None
    response_artifact: Artifact | None
    response_file_id: int | None
    response_written_bytes: int | None
    response_content_type_id: int | None
    response_content_type_name: str | None
    proxy_id: int | None
    request_artifact: Artifact | None = None
    request_file_id: int | None = None
    request_written_bytes: int | None = None
    request_content_type_id: int | None = None
    request_content_type_name: str | None = None
