"""Validation progress carried into the next turn with a stable failure identity."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from aichiver.packages.contracts import PackageCallFailed, PackageContractError, ValidationError, ValidationReport
from aichiver.packages.failures import validation_error

# A validation report can also accompany a host failure. Only confirmed
# package errors should send the author back to edit the candidate.
SCRIPT_FAILURES = (PackageCallFailed, PackageContractError)


@dataclass(frozen=True, slots=True)
class ValidationFeedback:
    error_type: str
    message: str
    traceback: str = ""
    # Timing/count differences must not defeat repeated-failure detection.
    report: ValidationReport | None = field(default=None, compare=False, hash=False)

    @classmethod
    def from_prompt(cls, value: dict) -> ValidationFeedback:
        error = value["error"]
        report = ValidationReport(
            value["seconds"], value["sdk_calls"], phase=value["phase"],
            stages=value["stages"], error=ValidationError(error["type"], error["message"], error["traceback"]),
            validation_scope=value["validation_scope"], snapshot_id=value.get("snapshot_id"),
        )
        return cls(error["type"], error["message"], error["traceback"], report)

    def to_prompt(self) -> dict[str, object]:
        report = self.report or ValidationReport(
            0.0, {}, phase="submission",
            error=ValidationError(self.error_type, self.message, self.traceback),
            validation_scope="submission",
        )
        return report.as_dict()

    def failure_key(self, candidate: str | list[str]) -> list:
        return [candidate, self.error_type, self.message, self.traceback]

    def __str__(self) -> str:
        return f"{self.error_type}: {self.message}" + (f"\n{self.traceback}" if self.traceback else "")


def validation_feedback(
    error: Exception, source: Path | None = None, *, phase: str = "validation", seconds: float = 0.0,
) -> ValidationFeedback:
    """Preserve runtime progress while retaining a stable, hashable failure identity."""
    report = getattr(error, "validation_report", None)
    if report is None:
        report = ValidationReport(
            seconds, {}, phase=phase, error=validation_error(error, source),
            validation_scope="rollback_lifecycle" if phase == "validation" else phase,
        )
    detail = report.error
    return ValidationFeedback(detail.error_type, detail.message, detail.traceback, report)
