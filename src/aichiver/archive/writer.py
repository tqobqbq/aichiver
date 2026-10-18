"""The one transaction-bound Capture/Artifact persistence implementation."""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.orm import Session

from site_package_sdk import ArchiveStoreResult, CaptureRef, FetchedResponse

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.archive.persistence import CaptureWriteIntent, insert_capture
from aichiver.archive.replay import capture_lookup
from aichiver.artifact_identity import artifact_content_key
from aichiver.capture_identity import capture_id_seed
from aichiver.db.codebooks import content_type_code
from aichiver.db.url_persistence import get_or_create_post_url, get_or_create_url
from aichiver.request_identity import normalize_http_body_identity, normalize_request_identity
from aichiver.url_identity import canonical_wire_url, url_identity

_OCTET_STREAM = "application/octet-stream"


class CaptureObserver(Protocol):
    """Observe one new GET in its caller-owned transaction; never commit it."""

    def __call__(
        self, session: Session, *, url_id: int, body: bytes, content_type: str, status_code: int,
    ) -> None: ...


class CaptureWriter:
    """Persist already-fetched bytes in the caller's root transaction.

    Conditional and unconditional writes share URL/request normalization,
    artifact storage and capture insertion. One row lock per request identity
    (the GET state row, which latest-capture readers also lock, or the POST URL
    row) serializes comparison and writing.
    """

    def __init__(
        self, session: Session, *, storage: LocalArtifactStorage,
        capture_observer: CaptureObserver | None = None,
    ) -> None:
        self._session = session
        self._storage = storage
        self._capture_observer = capture_observer

    def store(self, response: FetchedResponse, *, if_changed: bool = False) -> ArchiveStoreResult:
        """Store one fetched response, optionally reusing an unchanged Capture."""
        identity = url_identity(response.requested_url)
        requested_url = identity.canonical_url
        final_url = canonical_wire_url(response.final_url)
        body = normalize_http_body_identity(response.content_type or _OCTET_STREAM, response.body)
        content_key = artifact_content_key(body.body)
        request = (
            normalize_request_identity(response.request_content_type or _OCTET_STREAM, response.request_body)
            if response.request_method == "POST" else None
        )
        kind = "get" if request is None else "post"
        db = self._session
        with db.begin_nested():
            if request is None:
                url_id = get_or_create_url(db, identity, lock_state=True).id
            else:
                url_id = get_or_create_post_url(db, identity, request_content_type=request.content_type).id
            request_artifact_id = (
                None if request is None else store_artifact(db, request.body, storage=self._storage).id
            )
            if if_changed:
                saved = capture_lookup.latest_capture_selection(
                    db, capture_kind=kind, url_id=url_id,
                    request_artifact_id=request_artifact_id,
                )
                if saved is not None and (
                    saved.artifact.content_key == content_key
                    and saved.response_content_type == body.content_type
                    and saved.capture.http_status == response.status_code
                    and (saved.capture.final_url_override or saved.original_url) == final_url
                ):
                    return ArchiveStoreResult(CaptureRef(kind, saved.capture.id), created=False)
            inserted = insert_capture(
                db,
                seed=capture_id_seed(response.finished_at, response.elapsed_ns),
                intent=CaptureWriteIntent(
                    capture_kind=kind,
                    url_id=url_id,
                    response_artifact_id=store_artifact(
                        db, body.body, storage=self._storage, content_key=content_key,
                    ).id,
                    request_artifact_id=request_artifact_id,
                    http_status=response.status_code,
                    content_type_code=content_type_code(db, body.content_type),
                    final_url_override=final_url if final_url != requested_url else None,
                ),
            )
            if kind == "get" and response.status_code is not None and self._capture_observer is not None:
                self._capture_observer(
                    db, url_id=url_id, body=body.body, content_type=body.content_type,
                    status_code=response.status_code,
                )
            return ArchiveStoreResult(CaptureRef(kind, inserted), created=True)

__all__ = ["CaptureObserver", "CaptureWriter"]
