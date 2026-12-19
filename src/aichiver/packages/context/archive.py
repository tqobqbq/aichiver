"""Archive helpers bound to the session managed by SDK stage dispatch."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy.orm import Session

from site_package_sdk import ArchiveReadResult, ArchiveStoreResult, CaptureRef, FetchRequest, FetchedResponse

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.artifacts.shared import store_artifact
from aichiver.archive.replay import capture_lookup
from aichiver.archive.writer import CaptureWriter
from aichiver.db.models import Artifact
from aichiver.url_identity import canonical_wire_url


class DirectArchive:
    def __init__(
        self, session: Session, *, storage: LocalArtifactStorage,
        on_stored: Callable[[FetchedResponse, ArchiveStoreResult], None] | None = None,
        on_failure: Callable[..., None] | None = None,
    ) -> None:
        self._session = session
        self._storage = storage
        self._writer = CaptureWriter(session, storage=storage)
        self._on_stored = on_stored
        self._on_failure = on_failure

    def stage_failure(
        self, request: FetchRequest, *, error_kind: str, error_message: str | None = None,
        response: FetchedResponse | None = None,
    ) -> None:
        """Record one failed attempt durably before this SDK call returns.

        error_kind is network_error, timeout, http_error, content_decoding_error,
        not_found, validation_error, permission_denied, or runtime_error.
        None means no response/body was received; an actual empty response
        keeps body=b''. Report each failed attempt once: annotate its Capture
        if this call created one, otherwise append a failed Capture; never alter
        a reused historical Capture. Increment its apex failure count once.
        Later stage rollback preserves the receipt; validation and lifecycle
        write none. Admission does not support failure receipts.
        A dependency receipt does not settle an enclosing URL entry. If an error
        escapes that entry, the host also records its root request's failure unless
        already staged for that request. With no matching root response, that
        receipt has no body; distinct request identities can count on distinct apexes.
        """
        if self._on_failure is None:
            raise RuntimeError("failure receipts require a package operation")
        self._on_failure(request, error_kind=error_kind, error_message=error_message, response=response)

    def store(self, response: FetchedResponse, *, if_changed: bool = False) -> ArchiveStoreResult:
        """Store exact response body bytes and return capture identity + created.

        Only GET and POST can be archived. For http.request pass result.original.
        Example: archive.store(http.get(url), if_changed=True).
        if_changed reuses the latest capture when request/response are unchanged.
        FetchedResponse.with_content preserves acquisition time through processing;
        third-party acquisition must supply finished_at/elapsed_ns explicitly.
        In normal runtime the complete archive stage commits before this SDK
        call returns. Validation/lifecycle retain their enclosing transaction.
        """
        result = self._writer.store(response, if_changed=if_changed)
        if self._on_stored is not None:
            self._on_stored(response, result)
        return result

    def read(self, *, url: str, capture: CaptureRef) -> ArchiveReadResult:
        """Read retained response bytes/metadata; LookupError for a missing or mismatched Capture."""
        selection = capture_lookup.capture_selection(
            self._session, capture_kind=capture.kind, capture_id=capture.id,
        )
        if selection is None or selection.original_url != canonical_wire_url(url):
            raise LookupError(f"capture {capture.kind}:{capture.id} does not belong to {url}")
        return ArchiveReadResult(
            body=(None if selection.artifact is None else
                  capture_lookup.read_selection_bytes(selection, storage=self._storage)),
            content_type=selection.response_content_type,
            status_code=selection.capture.http_status,
            final_url=selection.capture.final_url_override or selection.original_url,
            content_encoding=selection.response_content_encoding,
            error_kind=selection.capture.error_kind,
            error_message=selection.capture.error_message,
            url_kind=selection.capture.url_kind,
        )

    def store_artifact(self, data: bytes) -> int:
        """Store content-deduplicated bytes and return their Artifact ID.

        Example: artifact_id = archive.store_artifact(response.body).
        Persist identity, media type and acquisition facts in your business tables;
        archive.read_artifact(artifact_id) reads bytes without a URL or Capture.
        The Artifact row commits before this SDK call returns in normal runtime;
        validation and lifecycle prepare keep it in their enclosing transaction.
        """
        return store_artifact(self._session, data, storage=self._storage).id

    def read_artifact(self, artifact_id: int) -> bytes:
        """Read stored bytes by their Artifact identity, without network access."""
        artifact = self._session.get(Artifact, artifact_id)
        if artifact is None:
            raise LookupError(f"artifact {artifact_id} does not exist")
        return capture_lookup.read_artifact_bytes(artifact, storage=self._storage)


__all__ = ["DirectArchive"]
