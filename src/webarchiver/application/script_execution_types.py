from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from webarchiver.script_runtime.binding import CaptureSettlementReceipt


@dataclass(slots=True)
class ScriptExecutionResult:
    """Platform view of one script execution.

    ``capture_kind``/``capture_id`` identify the frame's primary stored
    capture, read from the runtime's RecordedCapture channel — a script that
    stores nothing leaves them None. ``result`` is the platform-side evidence
    dict for that capture; the script's own return value is script-to-script
    communication and is not carried here. ``saved_record_count`` is separate
    typed platform evidence and is never recovered from ``result``. A
    non-empty capture identity has already been verified against the platform
    UoW/DB persistence boundary; callers never infer provenance from evidence
    supplied by the script.
    """

    script_path: str
    capture_id: int | None
    capture_kind: str | None
    script_id: int
    result: dict | None = None
    is_trial: bool = False
    trial_run_id: int | None = None
    worker_logs: list[dict[str, object]] = field(default_factory=list)
    saved_record_count: int | None = None
    settlement_receipt: CaptureSettlementReceipt | None = None


@dataclass(slots=True)
class TrialBlockedResult:
    package_id: int
    trial_run_id: int
    url: str
    reason: str = "trial_quota_exhausted"


@dataclass(slots=True)
class TrialCapturedResult:
    package_id: int
    trial_run_id: int
    status: str = "trial_captured"


class TrialExecutionError(RuntimeError):
    def __init__(
        self,
        *,
        package_id: int,
        trial_run_id: int,
        url: str,
        error_kind: str,
        evidence: dict[str, object] | None = None,
        failure_message: str | None = None,
    ) -> None:
        message = failure_message or error_kind
        super().__init__(f"Trial execution failed for package {package_id} run {trial_run_id}: {message}")
        self.package_id = package_id
        self.trial_run_id = trial_run_id
        self.url = url
        self.error_kind = error_kind
        self.evidence = dict(evidence or {})
        self.failure_message = str(message)[:1000]
        self.reason = "trial_execution_failed"


__all__ = [
    "ScriptExecutionResult",
    "TrialBlockedResult",
    "TrialCapturedResult",
    "TrialExecutionError",
]
