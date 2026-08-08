from __future__ import annotations

from typing import AbstractSet

from sqlalchemy.orm import Session

from webarchiver.application.archive_capture import (
    ArchiveCaptureRequest,
    ArchiveCaptureService,
)
from webarchiver.application.frontier import FrontierRunner
from webarchiver.capture.proxy_context import use_capture_proxy
from webarchiver.db.bootstrap import bootstrap_database
from webarchiver.db.models import Artifact, GetCapture, PostCapture
from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.storage.factory import build_artifact_storage


class ArchiveService:
    """Application facade for explicit archive capture and frontier routing."""

    def __init__(
        self,
        *,
        archive_capture: ArchiveCaptureService | None = None,
        frontier_runner: FrontierRunner | None = None,
    ) -> None:
        self.archive_capture = archive_capture or ArchiveCaptureService()
        self.frontier_runner = frontier_runner

    def bootstrap(self, db: Session) -> dict[str, int]:
        return bootstrap_database(db)

    def capture_url(
        self,
        db: Session,
        url: str,
        *,
        proxy_url: str | None = None,
        discover: bool | None = None,
        request_method: str | None = None,
        request_body: object | None = None,
        request_content_type: str | None = None,
        execution_scope: ExecutionFence,
    ) -> dict[str, object]:
        """Explicitly archive one URL.

        This method is intentionally distinct from routed execution. Calling
        it authorizes the URL/body/Artifact/Capture graph and nothing else;
        ``discover`` is accepted only at the old facade seam and has no
        implicit frontier effect.
        """

        del discover
        method = str(request_method or ("post" if request_body is not None else "get"))
        body = _request_bytes(request_body)
        request = ArchiveCaptureRequest(
            url=url,
            method=method,
            body=body,
            content_type=request_content_type,
        )
        try:
            with use_capture_proxy(proxy_url):
                result = self.archive_capture.capture(
                    db,
                    request,
                    execution_scope=execution_scope,
                )
            db.commit()
        except BaseException:
            db.rollback()
            raise
        return {"url": request.url, **result.as_dict()}

    def render_capture(
        self,
        db: Session,
        *,
        capture_kind: str,
        capture_id: int,
    ) -> str:
        kind = str(capture_kind).strip().lower()
        model = GetCapture if kind == "get" else PostCapture if kind == "post" else None
        if model is None:
            raise ValueError("capture_kind must be get or post")

        capture = db.get(model, capture_id)
        if capture is None or capture.is_deleted:
            raise LookupError(f"archive capture not found: {kind}:{capture_id}")
        artifact_id = (
            capture.artifact_id
            if kind == "get"
            else capture.response_artifact_id
        )
        artifact = db.get(Artifact, artifact_id) if artifact_id is not None else None
        if artifact is None or artifact.is_deleted:
            raise LookupError(f"archive Artifact not found: {kind}:{capture_id}")
        return build_artifact_storage().get_bytes(artifact.storage_path).decode(
            "utf-8",
            errors="replace",
        )

    def run_next_frontier(
        self,
        db: Session,
        *,
        proxy_url: str | None = None,
        discover: bool | None = None,
        exclude_url_ids: AbstractSet[int] | None = None,
        global_scope: object | None = None,
    ) -> dict[str, object] | None:
        if self.frontier_runner is None:
            raise RuntimeError("frontier package execution is not configured")
        kwargs: dict[str, object] = {}
        if exclude_url_ids is not None:
            kwargs["exclude_url_ids"] = exclude_url_ids
        if discover is not None:
            kwargs["discover"] = bool(discover)
        if global_scope is not None:
            kwargs["global_scope"] = global_scope
        with use_capture_proxy(proxy_url):
            return self.frontier_runner.run_next(db, **kwargs)


def _request_bytes(value: object | None) -> bytes:
    if value is None:
        return b""
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    raise TypeError("archive request body must be bytes or text")


__all__ = ["ArchiveService"]
