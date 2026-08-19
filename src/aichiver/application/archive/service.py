from __future__ import annotations

from sqlalchemy.orm import Session

from aichiver.application.archive.capture import (
    ArchiveCaptureRequest,
    ArchiveCaptureService,
)
from aichiver.capture.proxy_context import use_capture_proxy
from aichiver.capture.persistence import CaptureWriteReceipt
from aichiver.db.session import commit_outcome_may_be_unknown
from aichiver.execution_gates.context import ExecutionFence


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
    """Application facade for explicit durable archive capture."""

    def __init__(
        self,
        *,
        archive_capture: ArchiveCaptureService | None = None,
    ) -> None:
        self.archive_capture = (
            ArchiveCaptureService() if archive_capture is None else archive_capture
        )

    def capture_url(
        self,
        db: Session,
        url: str,
        *,
        proxy_url: str | None = None,
        proxy_endpoint_id: int | None = None,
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
            with use_capture_proxy(
                proxy_url,
                proxy_endpoint_id=proxy_endpoint_id,
            ):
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


def _request_bytes(value: object | None) -> bytes:
    if value is None:
        return b""
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    raise TypeError("archive request body must be bytes or text")


__all__ = ["ArchiveCommitOutcomeUnknown", "ArchiveService"]
