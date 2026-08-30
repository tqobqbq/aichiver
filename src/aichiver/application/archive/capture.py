from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import time
from threading import RLock
from typing import Callable

from sqlalchemy.orm import Session

from aichiver.capture.base import CaptureResult, validate_http_status
from aichiver.capture_identity import capture_id_seed
from aichiver.capture.network_policy import require_http_url_syntax
from aichiver.capture.politeness.contracts import RateLimitDeferred
from aichiver.capture.politeness.factory import apex_throttle
from aichiver.capture.politeness.postgres import canonical_apex_hostname
from aichiver.capture.proxy_context import current_capture_proxy
from aichiver.capture.persistence import (
    CapturePersistenceError,
    CaptureWriteIntent,
    CaptureWriteReceipt,
    capture_write_is_persisted,
    insert_capture,
)
from aichiver.capture.request_cost import request_cost_for_url
from aichiver.capture.requests_capture import CaptureTransportPool, request_url
from aichiver.db.codebooks import content_type_codes
from aichiver.db.session import fail_closed_savepoint
from aichiver.request_identity import (
    normalize_http_body_identity,
    normalize_request_identity,
)
from aichiver.execution_gates.context import ExecutionFence
from aichiver.settings import get_settings
from aichiver.storage.shared import (
    get_or_create_post_url,
    get_or_create_url,
    store_artifact,
)
from aichiver.storage.artifacts import ArtifactByteStorage
from aichiver.storage.factory import ArtifactStorageProvider, build_artifact_storage
from aichiver.url_identity import canonical_wire_url

_DEFAULT_POST_CONTENT_TYPE = "application/octet-stream"
_DEFAULT_RESPONSE_CONTENT_TYPE = "application/octet-stream"


@dataclass(frozen=True, slots=True)
class ArchiveCaptureRequest:
    """An explicit request to fetch and durably archive one response."""

    url: str
    method: str = "get"
    body: bytes = b""
    content_type: str | None = None

    def __post_init__(self) -> None:
        url = str(self.url or "").strip()
        method = str(self.method or "get").strip().lower()
        body = bytes(self.body)
        content_type = str(self.content_type or "").strip() or None
        require_http_url_syntax(url)
        if method not in {"get", "post"}:
            raise ValueError("archive capture method must be get or post")
        if method == "get" and (body or content_type is not None):
            raise ValueError(
                "GET archive capture cannot have a request body or Content-Type"
            )
        if method == "post" and content_type is None:
            content_type = _DEFAULT_POST_CONTENT_TYPE
        object.__setattr__(self, "url", url)
        object.__setattr__(self, "method", method)
        object.__setattr__(self, "body", body)
        object.__setattr__(self, "content_type", content_type)


@dataclass(frozen=True, slots=True)
class ArchiveCaptureResult:
    capture_kind: str
    capture_id: int
    url_id: int
    artifact_id: int
    request_artifact_id: int | None
    http_status: int | None
    content_type: str
    final_url: str
    finished_at: datetime
    persistence_receipt: CaptureWriteReceipt

    def as_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "capture_kind": self.capture_kind,
            "capture_id": self.capture_id,
            "url_id": self.url_id,
            "artifact_id": self.artifact_id,
            "http_status": self.http_status,
            "content_type": self.content_type,
            "final_url": self.final_url,
            "finished_at": self.finished_at,
        }
        if self.request_artifact_id is not None:
            payload["request_artifact_id"] = self.request_artifact_id
            payload["response_artifact_id"] = self.artifact_id
        return payload


ArchiveTransport = Callable[[ArchiveCaptureRequest, ExecutionFence], CaptureResult]
MonotonicNanoseconds = Callable[[], int]
UtcClock = Callable[[], datetime]
ArtifactStorageFactory = Callable[[], ArtifactByteStorage]


class ArchiveCaptureService:
    """The sole platform service that turns a fetch into an archive graph.

    The caller owns the surrounding transaction. Network work happens before
    the first content write, and the complete URL/body/Artifact/Capture graph
    is then written under one fail-closed savepoint.
    """

    def __init__(
        self,
        *,
        transport: ArchiveTransport | None = None,
        monotonic_ns: MonotonicNanoseconds | None = None,
        utc_now: UtcClock | None = None,
        artifact_storage: ArtifactStorageFactory = build_artifact_storage,
    ) -> None:
        self._transport = transport
        self._transport_pool = CaptureTransportPool() if transport is None else None
        self._monotonic_ns = monotonic_ns or time.monotonic_ns
        self._utc_now = utc_now or _utc_now
        self._artifact_storage = ArtifactStorageProvider(artifact_storage)
        self._closed = False
        self._close_lock = RLock()

    def capture(
        self,
        db: Session,
        request: ArchiveCaptureRequest,
        *,
        execution_scope: ExecutionFence,
    ) -> ArchiveCaptureResult:
        with self._close_lock:
            if self._closed:
                raise RuntimeError("archive capture service is closed")
        if not isinstance(db, Session):
            raise TypeError("archive capture requires a SQLAlchemy Session")
        if not isinstance(request, ArchiveCaptureRequest):
            raise TypeError("request must be an ArchiveCaptureRequest")

        try:
            execution_scope.assert_active()
        except BaseException as failure:
            execution_scope.quarantine(failure)
            raise
        started_ns = _monotonic_reading(self._monotonic_ns())
        response = (
            _fetch_archive_response(
                request,
                execution_scope,
                transport_pool=self._transport_pool,
            )
            if self._transport is None
            else self._transport(request, execution_scope)
        )
        finished_ns = _monotonic_reading(self._monotonic_ns())
        finished_at = self._utc_now()
        seed = capture_id_seed(finished_at, finished_ns - started_ns)
        if not isinstance(response, CaptureResult):
            raise TypeError("archive transport must return CaptureResult")
        try:
            execution_scope.assert_active()
        except BaseException as failure:
            execution_scope.quarantine(failure)
            raise
        http_status = validate_http_status(response.status_code)
        final_url = str(response.final_url or response.request_url or request.url)
        require_http_url_syntax(final_url)
        final_url = canonical_wire_url(final_url)
        multipart_boundary = get_settings().multipart_boundary
        response_identity = normalize_http_body_identity(
            str(response.content_type or "").strip() or _DEFAULT_RESPONSE_CONTENT_TYPE,
            _response_bytes(response),
            fixed_boundary=multipart_boundary,
        )
        response_bytes = response_identity.body
        response_content_type = response_identity.content_type
        with fail_closed_savepoint(db):
            if request.method == "post":
                assert request.content_type is not None
                request_identity = normalize_request_identity(
                    request.content_type,
                    request.body,
                    fixed_boundary=multipart_boundary,
                )
                url_row = get_or_create_post_url(
                    db,
                    request.url,
                    request_content_type=request_identity.content_type,
                )
                request_artifact = store_artifact(
                    db,
                    request_identity.body,
                    request_identity.content_type,
                    storage=self._artifact_storage.get(),
                )
                request_artifact_id = int(request_artifact.id)
            else:
                url_row = get_or_create_url(db, request.url)
                request_artifact_id = None

            response_artifact = store_artifact(
                db,
                response_bytes,
                response_content_type,
                storage=self._artifact_storage.get(),
            )
            intent = CaptureWriteIntent(
                capture_kind=request.method,
                url_id=int(url_row.id),
                response_artifact_id=int(response_artifact.id),
                request_artifact_id=request_artifact_id,
                http_status=http_status,
                content_type_code=content_type_codes.get_or_create(
                    db,
                    response_content_type,
                ),
                final_url_override=(
                    final_url if final_url != canonical_wire_url(request.url) else None
                ),
            )
            inserted = insert_capture(db, seed=seed, intent=intent)
            if not capture_write_is_persisted(
                db,
                result=inserted,
                intent=intent,
                expected_url=request.url,
            ):
                raise CapturePersistenceError(
                    "archive capture graph is incomplete: "
                    f"{request.method}:{inserted.capture_id}"
                )

        return ArchiveCaptureResult(
            capture_kind=request.method,
            capture_id=inserted.capture_id,
            url_id=int(url_row.id),
            artifact_id=int(response_artifact.id),
            request_artifact_id=request_artifact_id,
            http_status=http_status,
            content_type=response_content_type,
            final_url=final_url,
            finished_at=inserted.finished_at,
            persistence_receipt=CaptureWriteReceipt(
                result=inserted,
                intent=intent,
                expected_url=request.url,
            ),
        )

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            transport_pool = self._transport_pool
        if transport_pool is not None:
            transport_pool.close()


def _fetch_archive_response(
    request: ArchiveCaptureRequest,
    execution_scope: ExecutionFence,
    *,
    transport_pool: CaptureTransportPool | None = None,
) -> CaptureResult:
    decision = apex_throttle().reserve(
        canonical_apex_hostname(request.url),
        cost=request_cost_for_url(request.url),
        execution_scope=execution_scope,
    )
    if not decision.allowed:
        raise RateLimitDeferred(decision)
    proxy_url = current_capture_proxy()
    response = request_url(
        request.url,
        method=request.method,
        request_body=request.body if request.method == "post" else None,
        request_content_type=request.content_type,
        trust_env=False,
        url_validator=require_http_url_syntax,
        pin_direct_connections=proxy_url is None,
        pin_proxy_target_connections=proxy_url is not None,
        transport_pool=transport_pool,
    )
    return response


def _response_bytes(response: CaptureResult) -> bytes:
    if response.raw_bytes is not None:
        return bytes(response.raw_bytes)
    if response.text_content is not None:
        return response.text_content.encode("utf-8")
    if response.html is not None:
        return response.html.encode("utf-8")
    return b""


def _monotonic_reading(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuntimeError("capture monotonic clock returned an invalid reading")
    return value


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "ArchiveCaptureRequest",
    "ArchiveCaptureResult",
    "ArchiveCaptureService",
]
