from __future__ import annotations

from datetime import UTC, datetime
from typing import Mapping

from sqlalchemy.orm import Session

from site_package_sdk import ArchiveReadResult, CaptureRef, FetchedResponse
from aichiver.capture.base import validate_http_status
from aichiver.capture.persistence import (
    CapturePersistenceError,
    CaptureWriteIntent,
    capture_write_is_persisted,
    insert_capture,
    record_get_capture_summary,
)
from aichiver.capture_identity import capture_id_seed
from aichiver.db.codebooks import content_type_codes
from aichiver.db.session import fail_closed_savepoint
from aichiver.replay import capture_lookup
from aichiver.request_identity import (
    normalize_http_body_identity,
    normalize_request_identity,
    render_http_content_type,
)
from aichiver.settings import execution_settings
from aichiver.storage.shared import (
    get_or_create_post_url,
    get_or_create_url,
    store_artifact,
)
from aichiver.url_identity import canonical_wire_url

_OCTET_STREAM = "application/octet-stream"


class DirectArchive:
    """Archive adapter bound to the operation root transaction."""

    def __init__(self, session: Session, *, http: object) -> None:
        if not isinstance(session, Session):
            raise TypeError("direct archive requires a SQLAlchemy Session")
        if not callable(getattr(http, "get", None)) or not callable(
            getattr(http, "post", None)
        ):
            raise TypeError("direct archive requires a direct HTTP client")
        self._session = session
        self._http = http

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
    ) -> CaptureRef:
        if type(method) is not str:
            raise TypeError("archive capture method must be text")
        if type(body) is not bytes:
            raise TypeError("archive capture body must be bytes")
        canonical = canonical_wire_url(url)
        normalized_method = method.strip().upper()
        kwargs: dict[str, object] = {
            "headers": headers,
            "cookies": cookies,
            "timeout_seconds": timeout_seconds,
        }
        if normalized_method == "GET":
            if body or content_type is not None:
                raise ValueError("GET archive capture cannot include a request body")
            response = self._http.get(canonical, **kwargs)
        elif normalized_method == "POST":
            response = self._http.post(
                canonical,
                body=body,
                content_type=content_type,
                **kwargs,
            )
        else:
            raise ValueError("archive capture method must be GET or POST")
        if type(response) is not FetchedResponse:
            raise TypeError("direct HTTP client must return FetchedResponse")
        return self.store_response(response)

    def store_response(self, response: FetchedResponse) -> CaptureRef:
        if type(response) is not FetchedResponse:
            raise TypeError("archive response must be FetchedResponse")
        requested_url = canonical_wire_url(response.requested_url)
        final_url = canonical_wire_url(response.final_url)
        boundary = execution_settings().multipart_boundary
        normalized_response = normalize_http_body_identity(
            response.content_type or _OCTET_STREAM,
            response.body,
            fixed_boundary=boundary,
        )
        status = validate_http_status(response.status_code)
        seed = capture_id_seed(datetime.now(UTC), 0)

        with fail_closed_savepoint(self._session):
            if response.request_method == "POST":
                if response.request_body is None:
                    raise ValueError("POST archive response is missing request body")
                request_identity = normalize_request_identity(
                    response.request_content_type or _OCTET_STREAM,
                    response.request_body,
                    fixed_boundary=boundary,
                )
                url_row = get_or_create_post_url(
                    self._session,
                    requested_url,
                    request_content_type=request_identity.content_type,
                )
                request_artifact = store_artifact(
                    self._session,
                    request_identity.body,
                    request_identity.content_type,
                )
                request_artifact_id = int(request_artifact.id)
                kind = "post"
            else:
                url_row = get_or_create_url(self._session, requested_url)
                request_artifact_id = None
                kind = "get"

            response_artifact = store_artifact(
                self._session,
                normalized_response.body,
                normalized_response.content_type,
            )
            intent = CaptureWriteIntent(
                capture_kind=kind,
                url_id=int(url_row.id),
                response_artifact_id=int(response_artifact.id),
                request_artifact_id=request_artifact_id,
                proxy_endpoint_id=None,
                http_status=status,
                content_type_code=content_type_codes.get_or_create(
                    self._session,
                    normalized_response.content_type,
                ),
                final_url_override=(final_url if final_url != requested_url else None),
            )
            inserted = insert_capture(self._session, seed=seed, intent=intent)
            if not capture_write_is_persisted(
                self._session,
                result=inserted,
                intent=intent,
                expected_url=requested_url,
            ):
                raise CapturePersistenceError("direct archive graph is incomplete")
            if kind == "get":
                record_get_capture_summary(
                    self._session,
                    url_id=int(url_row.id),
                    capture_id=inserted.capture_id,
                )
        return CaptureRef(kind=kind, id=inserted.capture_id)

    def read(self, *, url: str, capture: CaptureRef) -> ArchiveReadResult:
        if type(capture) is not CaptureRef:
            raise TypeError("capture must be CaptureRef")
        requested_url = canonical_wire_url(url)
        selection = capture_lookup.capture_selection(
            self._session,
            capture_kind=capture.kind,
            capture_id=capture.id,
        )
        if selection is None:
            raise LookupError(f"capture does not exist: {capture.kind}:{capture.id}")
        if canonical_wire_url(selection.original_url) != requested_url:
            raise LookupError("capture does not belong to the requested URL")
        body = capture_lookup.read_selection_bytes(selection)
        stored_content_type = capture_lookup.response_content_type(selection)
        if stored_content_type is None:
            raise LookupError("capture content type is unavailable")
        content_type = render_http_content_type(
            stored_content_type,
            fixed_boundary=execution_settings().multipart_boundary,
        )
        final_url = canonical_wire_url(
            selection.capture.final_url_override or selection.original_url
        )
        return ArchiveReadResult(
            body=body,
            content_type=content_type,
            status_code=selection.capture.http_status,
            final_url=final_url,
        )


__all__ = ["DirectArchive"]
