"""The one transaction-bound Capture/Artifact persistence implementation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy.orm import Session

from site_package_sdk import ArchiveStoreResult, CaptureRef, FetchRequest, FetchedResponse

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.archive.persistence import CaptureWriteIntent, insert_capture
from aichiver.archive.replay import capture_lookup
from aichiver.artifact_identity import artifact_content_key
from aichiver.capture_identity import capture_id_seed
from aichiver.db.codebooks import content_type_code
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.url_persistence import get_or_create_post_url, get_or_create_url
from aichiver.http_content_encoding import ContentDecodingError
from aichiver.http_content_type import encode_response_content_type_identity
from aichiver.request_identity import normalize_request_identity
from aichiver.url_identity import canonical_wire_url, url_identity

_OCTET_STREAM = "application/octet-stream"


class CaptureObserver(Protocol):
    """Observe decoded new GET content in its caller's transaction; never commit it."""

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
        """Store exact entity bytes, optionally reusing an unchanged Capture.

        Parsing observers receive a separately decoded copy after persistence;
        an invalid content encoding cannot prevent retention of the entity.
        """
        return self._store(
            FetchRequest(response.requested_url, method=response.request_method,
                         body=response.request_body or b"", content_type=response.request_content_type),
            response=response, if_changed=if_changed, finished_at=response.finished_at,
            elapsed_ns=response.elapsed_ns,
        )

    def store_failure(
        self, request: FetchRequest, *, error_kind: GetUrlErrorKind,
        response: FetchedResponse | None = None, error_message: str | None = None,
        finished_at: datetime | None = None,
    ) -> ArchiveStoreResult:
        """Append an independent failed attempt; absent response bytes have no Artifact."""
        return self._store(
            request, response=response, if_changed=False, error_kind=error_kind,
            error_message=error_message,
            finished_at=finished_at or (response.finished_at if response is not None else datetime.now(UTC)),
            elapsed_ns=0 if response is None else response.elapsed_ns,
        )

    def _store(
        self, fetch: FetchRequest, *, response: FetchedResponse | None, if_changed: bool,
        finished_at: datetime, elapsed_ns: int, error_kind: GetUrlErrorKind | None = None,
        error_message: str | None = None,
    ) -> ArchiveStoreResult:
        identity = url_identity(fetch.url)
        requested_url = identity.canonical_url
        final_url = requested_url if response is None else canonical_wire_url(response.final_url)
        content_type = _OCTET_STREAM if response is None else response.content_type or _OCTET_STREAM
        content_encoding = None if response is None else response.content_encoding
        body = None if response is None else response.body
        content_key = None if body is None else artifact_content_key(body)
        request = (normalize_request_identity(fetch.content_type or _OCTET_STREAM, fetch.body)
                   if fetch.method == "POST" else None)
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
                    db, capture_kind=kind, url_id=url_id, request_artifact_id=request_artifact_id,
                )
                if saved is not None and saved.capture.error_kind is None and saved.artifact is not None and (
                    saved.artifact.content_key == content_key
                    and saved.response_content_type == content_type
                    and saved.response_content_encoding == content_encoding
                    and saved.capture.http_status == response.status_code
                    and (saved.capture.final_url_override or saved.original_url) == final_url
                ):
                    return ArchiveStoreResult(CaptureRef(kind, saved.capture.id), created=False)
            inserted = insert_capture(
                db,
                seed=capture_id_seed(finished_at, elapsed_ns),
                intent=CaptureWriteIntent(
                    capture_kind=kind, url_id=url_id,
                    response_artifact_id=(None if body is None else store_artifact(
                        db, body, storage=self._storage, content_key=content_key,
                    ).id),
                    request_artifact_id=request_artifact_id,
                    http_status=None if response is None else response.status_code,
                    content_type_code=content_type_code(db, encode_response_content_type_identity(
                        content_type, content_encoding,
                    )),
                    final_url_override=final_url if final_url != requested_url else None,
                    error_kind=error_kind, error_message=error_message,
                ),
            )
            if (error_kind is None and kind == "get" and response.status_code is not None
                    and self._capture_observer is not None):
                try:
                    decoded = response.decoded_body()
                except ContentDecodingError:
                    pass  # Preserve undecodable evidence without training on it.
                else:
                    self._capture_observer(
                        db, url_id=url_id, body=decoded, content_type=content_type,
                        status_code=response.status_code,
                    )
            return ArchiveStoreResult(CaptureRef(kind, inserted), created=True)

__all__ = ["CaptureObserver", "CaptureWriter"]
