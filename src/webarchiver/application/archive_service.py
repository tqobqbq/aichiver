from __future__ import annotations

from collections.abc import Callable
from typing import AbstractSet

from sqlalchemy.orm import Session

from webarchiver.application.archive_capture import (
    ArchiveCaptureRequest,
    ArchiveCaptureService,
)
from webarchiver.application.frontier import FrontierRunner
from webarchiver.capture.proxy_context import use_capture_proxy
from webarchiver.capture.persistence import CaptureWriteReceipt
from webarchiver.db.bootstrap import ArtifactBootstrapStorage, bootstrap_database
from webarchiver.db.session import commit_outcome_may_be_unknown
from webarchiver.replay import capture_lookup
from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.storage.factory import build_artifact_storage


class ArchiveCommitOutcomeUnknown(RuntimeError):
    """The database did not acknowledge the archive transaction's COMMIT."""

    def __init__(self, receipt: CaptureWriteReceipt) -> None:
        if not isinstance(receipt, CaptureWriteReceipt):
            raise TypeError("archive indeterminate outcome requires a write receipt")
        self.receipt = receipt
        super().__init__(
            "archive Capture COMMIT outcome is indeterminate; reconcile the original "
            f"candidate {receipt.intent.capture_kind}:{receipt.result.capture_id}"
        )


class ArchiveService:
    """Application facade for explicit archive capture and frontier routing."""

    def __init__(
        self,
        *,
        archive_capture: ArchiveCaptureService | None = None,
        frontier_runner: FrontierRunner | None = None,
        artifact_storage_factory: Callable[[], ArtifactBootstrapStorage] | None = None,
    ) -> None:
        self.archive_capture = archive_capture or ArchiveCaptureService()
        self.frontier_runner = frontier_runner
        self._artifact_storage_factory = (
            artifact_storage_factory or build_artifact_storage
        )

    def bootstrap(self, db: Session) -> dict[str, int]:
        return bootstrap_database(
            db,
            storage=self._artifact_storage_factory(),
        )

    def capture_url(
        self,
        db: Session,
        url: str,
        *,
        proxy_url: str | None = None,
        request_method: str | None = None,
        request_body: object | None = None,
        request_content_type: str | None = None,
        execution_scope: ExecutionFence,
    ) -> dict[str, object]:
        """Explicitly archive one URL.

        This method is intentionally distinct from routed execution. Calling
        it authorizes the URL/body/Artifact/Capture graph and nothing else.
        Frontier discovery is only performed by routed execution.
        """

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
        except BaseException:
            db.rollback()
            raise
        try:
            db.commit()
        except BaseException as failure:
            if not commit_outcome_may_be_unknown(failure):
                try:
                    db.rollback()
                except BaseException as rollback_failure:
                    failure.add_note(
                        "session cleanup after rejected COMMIT also failed: "
                        f"{type(rollback_failure).__name__}"
                    )
                raise
            indeterminate = ArchiveCommitOutcomeUnknown(result.persistence_receipt)
            try:
                execution_scope.quarantine(failure)
            except BaseException as quarantine_failure:
                indeterminate.add_note(
                    "execution-scope quarantine also failed: "
                    f"{type(quarantine_failure).__name__}"
                )
            try:
                db.rollback()
            except BaseException as rollback_failure:
                indeterminate.add_note(
                    "session cleanup after indeterminate COMMIT also failed: "
                    f"{type(rollback_failure).__name__}"
                )
            raise indeterminate from failure
        return {"url": request.url, **result.as_dict()}

    def render_capture(
        self,
        db: Session,
        *,
        capture_kind: str,
        capture_id: int,
    ) -> str:
        kind = str(capture_kind).strip().lower()
        if kind not in {"get", "post"}:
            raise ValueError("capture_kind must be get or post")

        try:
            selection = capture_lookup.capture_selection(
                db,
                capture_kind=kind,
                capture_id=capture_id,
            )
        except capture_lookup.ReplayGraphError as exc:
            raise LookupError(
                f"archive capture graph is incomplete: {kind}:{capture_id}"
            ) from exc
        if selection is None:
            raise LookupError(f"archive capture not found: {kind}:{capture_id}")
        return capture_lookup.read_selection_bytes(selection).decode(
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


__all__ = ["ArchiveCommitOutcomeUnknown", "ArchiveService"]
