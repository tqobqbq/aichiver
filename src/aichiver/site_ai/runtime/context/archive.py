from __future__ import annotations

from datetime import UTC, datetime
from collections.abc import Callable
from typing import Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from site_package_sdk import (
    ArchiveReadResult,
    ArchiveStoreResult,
    CaptureRef,
    FetchedResponse,
)
from aichiver.artifact_identity import artifact_content_key
from aichiver.capture.base import validate_http_status
from aichiver.capture.persistence import (
    CapturePersistenceError,
    CaptureWriteIntent,
    capture_write_is_persisted,
    insert_capture,
)
from aichiver.capture_identity import capture_id_seed
from aichiver.db.codebooks import content_type_codes
from aichiver.db.models import Artifact, GetCapture, GetUrl, PostCapture, PostUrl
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
from aichiver.storage.artifacts import ArtifactByteStorage
from aichiver.storage.factory import ArtifactStorageProvider, build_artifact_storage
from aichiver.url_identity import canonical_wire_url

_OCTET_STREAM = "application/octet-stream"


ArtifactStorageFactory = Callable[[], ArtifactByteStorage]


class DirectArchive:
    """Archive adapter bound to the operation root transaction."""

    def __init__(
        self,
        session: Session,
        *,
        http: object,
        artifact_storage: ArtifactStorageFactory = build_artifact_storage,
    ) -> None:
        if not isinstance(session, Session):
            raise TypeError("direct archive requires a SQLAlchemy Session")
        if not callable(getattr(http, "get", None)) or not callable(
            getattr(http, "post", None)
        ):
            raise TypeError("direct archive requires a direct HTTP client")
        if not callable(artifact_storage):
            raise TypeError("artifact_storage must be callable")
        self._session = session
        self._http = http
        self._artifact_storage = ArtifactStorageProvider(artifact_storage)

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
                    storage=self._artifact_storage.get(),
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
                storage=self._artifact_storage.get(),
            )
            intent = CaptureWriteIntent(
                capture_kind=kind,
                url_id=int(url_row.id),
                response_artifact_id=int(response_artifact.id),
                request_artifact_id=request_artifact_id,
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
        return CaptureRef(kind=kind, id=inserted.capture_id)

    def store_response_if_changed(
        self,
        response: FetchedResponse,
    ) -> ArchiveStoreResult:
        """Create a Capture only when the latest exact request identity changed.

        Artifact byte identity already deduplicates payload storage. This method
        additionally avoids a new Capture row—and therefore a new capture time—
        when normalized bytes, response metadata, and final URL are unchanged.
        The URL attempt summary remains a separate mutable platform concern.
        """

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
        response_key = artifact_content_key(normalized_response.body)
        kind: str
        request_key = None
        request_artifact_id: int | None = None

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
                request_key = artifact_content_key(request_identity.body)
                url_model = PostUrl
                capture_model = PostCapture
                kind = "post"
            elif response.request_method == "GET":
                if (
                    response.request_body is not None
                    or response.request_content_type is not None
                ):
                    raise ValueError(
                        "GET archive response identity must not include a body"
                    )
                url_row = get_or_create_url(self._session, requested_url)
                url_model = GetUrl
                capture_model = GetCapture
                kind = "get"
            else:
                raise ValueError("archive response method must be GET or POST")

            locked_id = self._session.scalar(
                select(url_model.id)
                .where(url_model.id == int(url_row.id))
                .with_for_update()
            )
            if locked_id != int(url_row.id):
                raise CapturePersistenceError("archive URL identity lock failed")

            if kind == "post":
                assert request_key is not None
                request_artifact_id = self._session.scalar(
                    select(Artifact.id).where(Artifact.content_key == request_key)
                )

            predicates = [capture_model.url_id == int(url_row.id)]
            if kind == "post":
                if request_artifact_id is None:
                    latest_capture_id = None
                else:
                    predicates.append(
                        PostCapture.request_artifact_id == request_artifact_id
                    )
                    latest_capture_id = self._session.scalar(
                        select(PostCapture.id)
                        .where(*predicates)
                        .order_by(PostCapture.id.desc())
                        .limit(1)
                    )
            else:
                latest_capture_id = self._session.scalar(
                    select(GetCapture.id)
                    .where(*predicates)
                    .order_by(GetCapture.id.desc())
                    .limit(1)
                )

            if latest_capture_id is not None:
                selection = capture_lookup.capture_selection(
                    self._session,
                    capture_kind=kind,
                    capture_id=int(latest_capture_id),
                )
                if selection is None:
                    raise CapturePersistenceError(
                        "latest archive Capture graph is incomplete"
                    )
                selected_final_url = canonical_wire_url(
                    selection.capture.final_url_override or selection.original_url
                )
                same_request = kind == "get" or (
                    selection.request_artifact is not None
                    and request_artifact_id is not None
                    and int(selection.request_artifact.id) == request_artifact_id
                )
                if (
                    selection.kind == kind
                    and canonical_wire_url(selection.original_url) == requested_url
                    and same_request
                    and selection.artifact.content_key == response_key
                    and selection.response_content_type
                    == normalized_response.content_type
                    and selection.capture.http_status == status
                    and selected_final_url == final_url
                ):
                    return ArchiveStoreResult(
                        CaptureRef(kind=kind, id=int(latest_capture_id)),
                        created=False,
                    )

            return ArchiveStoreResult(
                self.store_response(response),
                created=True,
            )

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
        body = capture_lookup.read_selection_bytes(
            selection,
            storage=self._artifact_storage.get(),
        )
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
