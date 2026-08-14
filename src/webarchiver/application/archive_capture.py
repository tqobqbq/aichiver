from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable

from sqlalchemy.orm import Session

from webarchiver.capture.base import CaptureResult, validate_http_status
from webarchiver.capture.global_politeness import canonical_apex_hostname
from webarchiver.capture.network_policy import require_public_http_url
from webarchiver.capture.politeness import RateLimitDeferred, apex_throttle
from webarchiver.capture.persistence import CapturePersistenceError, capture_is_persisted
from webarchiver.capture.request_cost import request_cost_for_url
from webarchiver.capture.requests_capture import request_url
from webarchiver.db.codebooks import content_type_codes
from webarchiver.db.models import GetCapture, PostCapture
from webarchiver.db.session import fail_closed_savepoint
from webarchiver.request_identity import (
    normalize_http_body_identity,
    normalize_request_identity,
)
from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.settings import get_settings
from webarchiver.storage.shared import (
    get_or_create_post_url,
    get_or_create_url,
    store_artifact,
)
from webarchiver.url_identity import canonical_wire_url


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
        require_public_http_url(url)
        if method not in {"get", "post"}:
            raise ValueError("archive capture method must be get or post")
        if method == "get" and (body or content_type is not None):
            raise ValueError("GET archive capture cannot have a request body or Content-Type")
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


class ArchiveCaptureService:
    """The sole platform service that turns a fetch into an archive graph.

    The caller owns the surrounding transaction. Network work happens before
    the first content write, and the complete URL/body/Artifact/Capture graph
    is then written under one fail-closed savepoint.
    """

    def __init__(self, *, transport: ArchiveTransport | None = None) -> None:
        self._transport = transport or _fetch_archive_response

    def capture(
        self,
        db: Session,
        request: ArchiveCaptureRequest,
        *,
        execution_scope: ExecutionFence,
    ) -> ArchiveCaptureResult:
        if not isinstance(db, Session):
            raise TypeError("archive capture requires a SQLAlchemy Session")
        if not isinstance(request, ArchiveCaptureRequest):
            raise TypeError("request must be an ArchiveCaptureRequest")

        started_at = datetime.now(UTC)
        try:
            execution_scope.assert_active()
        except BaseException as failure:
            execution_scope.quarantine(failure)
            raise
        response = self._transport(request, execution_scope)
        if not isinstance(response, CaptureResult):
            raise TypeError("archive transport must return CaptureResult")
        http_status = validate_http_status(response.status_code)
        final_url = str(response.final_url or response.request_url or request.url)
        require_public_http_url(final_url)
        final_url = canonical_wire_url(final_url)
        multipart_boundary = get_settings().multipart_boundary
        response_identity = normalize_http_body_identity(
            str(response.content_type or "").strip()
            or _DEFAULT_RESPONSE_CONTENT_TYPE,
            _response_bytes(response),
            fixed_boundary=multipart_boundary,
        )
        response_bytes = response_identity.body
        response_content_type = response_identity.content_type
        finished_at = datetime.now(UTC)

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
                )
                request_artifact_id = int(request_artifact.id)
            else:
                url_row = get_or_create_url(db, request.url)
                request_artifact_id = None

            response_artifact = store_artifact(
                db,
                response_bytes,
                response_content_type,
            )
            common: dict[str, object] = {
                "url_id": int(url_row.id),
                "proxy_endpoint_id": _proxy_endpoint_id(response),
                "http_status": http_status,
                "content_type_code": content_type_codes.get_or_create(
                    db,
                    response_content_type,
                ),
                "final_url_override": (
                    final_url
                    if final_url != str(url_row.original_url)
                    else None
                ),
                "started_at": started_at,
                "finished_at": finished_at,
            }
            if request.method == "post":
                capture = PostCapture(
                    request_artifact_id=request_artifact_id,
                    response_artifact_id=int(response_artifact.id),
                    **common,
                )
            else:
                capture = GetCapture(
                    artifact_id=int(response_artifact.id),
                    **common,
                )
            db.add(capture)
            db.flush()
            if not capture_is_persisted(
                db,
                capture_kind=request.method,
                capture_id=int(capture.id),
                expected_url=request.url,
            ):
                raise CapturePersistenceError(
                    f"archive capture graph is incomplete: {request.method}:{capture.id}"
                )

        return ArchiveCaptureResult(
            capture_kind=request.method,
            capture_id=int(capture.id),
            url_id=int(url_row.id),
            artifact_id=int(response_artifact.id),
            request_artifact_id=request_artifact_id,
            http_status=http_status,
            content_type=response_content_type,
            final_url=final_url,
            finished_at=finished_at,
        )


def _fetch_archive_response(
    request: ArchiveCaptureRequest,
    execution_scope: ExecutionFence,
) -> CaptureResult:
    decision = apex_throttle().reserve(
        canonical_apex_hostname(request.url),
        cost=request_cost_for_url(request.url),
        execution_scope=execution_scope,
    )
    if not decision.allowed:
        raise RateLimitDeferred(decision)
    return request_url(
        request.url,
        method=request.method,
        request_body=request.body if request.method == "post" else None,
        request_content_type=request.content_type,
        url_validator=require_public_http_url,
    )


def _response_bytes(response: CaptureResult) -> bytes:
    if response.raw_bytes is not None:
        return bytes(response.raw_bytes)
    if response.text_content is not None:
        return response.text_content.encode("utf-8")
    if response.html is not None:
        return response.html.encode("utf-8")
    return b""


def _proxy_endpoint_id(response: CaptureResult) -> int | None:
    metadata = response.metadata if isinstance(response.metadata, dict) else {}
    value = metadata.get("proxy_endpoint_id")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


__all__ = [
    "ArchiveCaptureRequest",
    "ArchiveCaptureResult",
    "ArchiveCaptureService",
]
