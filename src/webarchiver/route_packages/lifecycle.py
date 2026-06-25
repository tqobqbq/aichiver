from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

RoutePackageStatus = Literal["staging", "candidate", "approved", "autonomous", "finalized", "frozen", "refused"]
TrialStatus = Literal["running", "candidate", "failed"]
AcceptanceStatus = Literal["not_evaluated", "accepted", "needs_review"]

PRODUCTION_PACKAGE_STATUSES: frozenset[RoutePackageStatus] = frozenset({"approved", "autonomous", "finalized"})
REJECTABLE_PACKAGE_STATUSES: frozenset[RoutePackageStatus] = frozenset({"candidate", "staging", "frozen"})


@dataclass(frozen=True, slots=True)
class TrialSuccessDecision:
    consecutive_successes: int
    trial_status: TrialStatus | None
    acceptance_status: AcceptanceStatus
    acceptance_reason: str
    package_status: RoutePackageStatus | None


@dataclass(frozen=True, slots=True)
class TrialFailureDecision:
    trial_status: TrialStatus
    acceptance_status: AcceptanceStatus
    acceptance_reason: str
    package_status: RoutePackageStatus
    consecutive_successes: int = 0


@dataclass(frozen=True, slots=True)
class ProductionCheckpointDecision:
    should_open_review: bool
    action: str | None


def approve_package(
    package: object,
    *,
    review_note: str | None,
    approved_git_commit: str | None,
    reviewed_at: datetime | None = None,
) -> None:
    now = reviewed_at or datetime.now(UTC)
    setattr(package, "status", "approved")
    setattr(package, "reviewed_at", now)
    setattr(package, "approved_at", now)
    setattr(package, "review_note", review_note)
    setattr(package, "failure_summary_json", None)
    setattr(package, "approved_git_commit", approved_git_commit)


def reject_package(package: object, *, review_note: str | None, reviewed_at: datetime | None = None) -> None:
    setattr(package, "status", "refused")
    setattr(package, "reviewed_at", reviewed_at or datetime.now(UTC))
    setattr(package, "review_note", review_note)
    setattr(package, "failure_summary_json", None)


def freeze_package(package: object, *, failure_summary: dict[str, object] | None = None) -> None:
    setattr(package, "status", "frozen")
    if failure_summary is not None:
        setattr(package, "failure_summary_json", failure_summary)


def finalize_package(package: object, *, reviewed_at: datetime | None = None) -> None:
    setattr(package, "status", "finalized")
    setattr(package, "reviewed_at", reviewed_at or datetime.now(UTC))


def mark_package_rewrite_in_progress(package: object, *, rewrite_package_id: int) -> bool:
    evidence_cleared = getattr(package, "failure_summary_json", None) is not None
    setattr(package, "status", "refused")
    setattr(package, "review_note", f"rewritten by site AI package {rewrite_package_id}")
    setattr(package, "failure_summary_json", None)
    return evidence_cleared


def require_status(*, package_id: int, status: str, expected: set[str] | frozenset[str], action: str) -> None:
    if status in expected:
        return
    expected_text = ", ".join(sorted(expected))
    raise ValueError(f"site_ai package {package_id} cannot {action} from status {status!r}; expected {expected_text}")


def trial_success_decision(*, current_consecutive_successes: int, required_successes: int) -> TrialSuccessDecision:
    if required_successes < 1:
        raise ValueError("required_successes must be >= 1")
    next_successes = max(0, current_consecutive_successes) + 1
    if next_successes >= required_successes:
        return TrialSuccessDecision(
            consecutive_successes=next_successes,
            trial_status="candidate",
            acceptance_status="accepted",
            acceptance_reason="required_consecutive_successes_satisfied",
            package_status="candidate",
        )
    return TrialSuccessDecision(
        consecutive_successes=next_successes,
        trial_status=None,
        acceptance_status="not_evaluated",
        acceptance_reason="awaiting_required_consecutive_successes",
        package_status=None,
    )


def trial_failure_decision() -> TrialFailureDecision:
    return TrialFailureDecision(
        trial_status="failed",
        acceptance_status="needs_review",
        acceptance_reason="trial_assert_or_runtime_failure",
        package_status="frozen",
    )


def production_checkpoint_decision(
    *,
    package_status: str,
    production_success_count: int,
    threshold: int,
    checkpoint_action: str | None,
) -> ProductionCheckpointDecision:
    if threshold < 1:
        raise ValueError("threshold must be >= 1")
    review_pending = checkpoint_action in {"llm_review_due", "human_finalize_due", "human_review_continue", "finalized"}
    should_open = package_status == "approved" and production_success_count == threshold and not review_pending
    return ProductionCheckpointDecision(
        should_open_review=should_open,
        action="llm_review_due" if should_open else None,
    )


__all__ = [
    "AcceptanceStatus",
    "PRODUCTION_PACKAGE_STATUSES",
    "ProductionCheckpointDecision",
    "REJECTABLE_PACKAGE_STATUSES",
    "RoutePackageStatus",
    "TrialFailureDecision",
    "TrialStatus",
    "TrialSuccessDecision",
    "approve_package",
    "finalize_package",
    "freeze_package",
    "mark_package_rewrite_in_progress",
    "production_checkpoint_decision",
    "reject_package",
    "require_status",
    "trial_failure_decision",
    "trial_success_decision",
]
