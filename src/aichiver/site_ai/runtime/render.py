from __future__ import annotations

from typing import Protocol
from uuid import uuid4

from site_package_sdk import CaptureRef, RenderResult
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_result,
    encode_operation_envelope,
)
from aichiver.site_ai.runtime.protocol.contracts import (
    OperationCodecError,
    OperationKind,
)
from aichiver.site_ai.runtime.protocol.operations import (
    OperationEnvelope,
    RenderOperation,
)
from aichiver.site_ai.runtime.worker import (
    TrustedPackageWorker,
    WorkerCrashed,
    WorkerExecutionError,
    WorkerProtocolError,
    WorkerTimedOut,
)
from aichiver.url_identity import canonical_wire_url


class PackageRenderError(RuntimeError):
    pass


class PackageRenderBindingChanged(PackageRenderError):
    pass


class PackageRenderFailed(PackageRenderError):
    pass


class PackageRenderUnavailable(PackageRenderError):
    pass


class RenderWorker(Protocol):
    def execute(self, envelope: dict[str, object]) -> object: ...


class PackageRenderService:
    """Dispatch one already graph-validated render operation."""

    def __init__(self, worker: RenderWorker | None = None) -> None:
        self.worker = worker or TrustedPackageWorker()
        if not callable(getattr(self.worker, "execute", None)):
            raise TypeError("render worker must define execute(envelope)")

    def render(self, *, url: str, capture: CaptureRef) -> RenderResult:
        canonical = canonical_wire_url(url)
        if type(capture) is not CaptureRef:
            raise TypeError("capture must be CaptureRef")
        try:
            envelope = encode_operation_envelope(
                OperationEnvelope(
                    RenderOperation(canonical, capture),
                    trace_id=uuid4().hex,
                )
            )
            raw = self.worker.execute(envelope)
            result = decode_operation_result(
                raw,
                expected_operation=OperationKind.RENDER,
            )
            if type(result) is not RenderResult:
                raise TypeError("render worker returned the wrong result type")
            return result
        except WorkerExecutionError as exc:
            if exc.error_kind in {"LookupError", "OperationSelectionConflict"}:
                raise PackageRenderBindingChanged(exc.worker_message) from exc
            raise PackageRenderFailed(exc.worker_message) from exc
        except (
            WorkerCrashed,
            WorkerTimedOut,
            WorkerProtocolError,
            OperationCodecError,
        ) as exc:
            raise PackageRenderUnavailable(str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise PackageRenderUnavailable(str(exc)) from exc


__all__ = [
    "PackageRenderBindingChanged",
    "PackageRenderError",
    "PackageRenderFailed",
    "PackageRenderService",
    "PackageRenderUnavailable",
    "RenderWorker",
]
