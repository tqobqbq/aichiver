from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class ScriptExecutionResult:
    script_path: str
    capture_id: int
    capture_kind: str
    script_id: int
    result: dict | None = None
    is_trial: bool = False
    trial_run_id: int | None = None
    worker_logs: list[dict[str, object]] = field(default_factory=list)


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
    ) -> None:
        super().__init__(f"Trial execution failed for package {package_id} run {trial_run_id}: {error_kind}")
        self.package_id = package_id
        self.trial_run_id = trial_run_id
        self.url = url
        self.error_kind = error_kind
        self.reason = "trial_execution_failed"


__all__ = [
    "ScriptExecutionResult",
    "TrialBlockedResult",
    "TrialCapturedResult",
    "TrialExecutionError",
]
