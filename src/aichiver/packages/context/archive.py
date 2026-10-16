"""The package-facing archive capability bound to the operation's root transaction."""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy.orm import Session

from site_package_sdk import ArchiveReadResult, ArchiveStoreResult, CaptureRef, FetchedResponse

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay import capture_lookup
from aichiver.archive.writer import CaptureObserver, CaptureWriter
from aichiver.artifact_identity import artifact_size_bytes
from aichiver.db.models import Artifact
from aichiver.request_identity import render_http_content_type
from aichiver.url_identity import canonical_wire_url


class DirectArchive:
    def __init__(
        self, session: Session, *, http: object, storage: LocalArtifactStorage,
        capture_observer: CaptureObserver | None = None,
    ) -> None:
        self._session = session
        self._http = http
        self._storage = storage
        self._writer = CaptureWriter(session, storage=storage, capture_observer=capture_observer)

    def capture(
        self,
        url: str,
        *,
        method: str = "GET",
        body: bytes = b"",
        content_type: str | None = None,
        headers: Mapping[str, str] | None = None,
        cookies: tuple[Mapping[str, object], ...] = (),
        timeout_seconds: float | None = None,
        proxy_url: str | None = None,
    ) -> CaptureRef:
        options = {
            "headers": headers, "cookies": cookies,
            "timeout_seconds": timeout_seconds, "proxy_url": proxy_url,
        }
        if method.upper() == "POST":
            response = self._http.post(url, body=body, content_type=content_type, **options)
        elif method.upper() == "GET" and not body and content_type is None:
            response = self._http.get(url, **options)
        else:
            raise ValueError("archive capture is a GET without a body or a POST")
        return self.store_response(response)

    def store_response(self, response: FetchedResponse) -> CaptureRef:
        return self._writer.write(response)

    def store_response_if_changed(self, response: FetchedResponse) -> ArchiveStoreResult:
        return self._writer.write_if_changed(response)

    def read(self, *, url: str, capture: CaptureRef) -> ArchiveReadResult:
        selection = capture_lookup.capture_selection(
            self._session, capture_kind=capture.kind, capture_id=capture.id,
        )
        if selection is None or selection.original_url != canonical_wire_url(url):
            raise LookupError(f"capture {capture.kind}:{capture.id} does not belong to {url}")
        return ArchiveReadResult(
            body=capture_lookup.read_selection_bytes(selection, storage=self._storage),
            content_type=render_http_content_type(selection.response_content_type),
            status_code=selection.capture.http_status,
            final_url=selection.capture.final_url_override or selection.original_url,
        )


    def read_artifact(self, artifact_id: int) -> bytes:
        """Read stored bytes by their Artifact identity, without network access."""
        artifact = self._session.get(Artifact, artifact_id)
        if artifact is None:
            raise LookupError(f"artifact {artifact_id} does not exist")
        return self._storage.get_bytes(artifact.id, artifact_size_bytes(artifact.content_key))


__all__ = ["DirectArchive"]
