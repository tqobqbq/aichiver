from __future__ import annotations

import pytest

from webarchiver.route_packages.lifecycle import (
    approve_package,
    finalize_package,
    freeze_package,
    mark_package_rewrite_in_progress,
    production_checkpoint_decision,
    reject_package,
    require_status,
    trial_failure_decision,
    trial_success_decision,
)


def test_documented_trial_success_transitions() -> None:
    pending = trial_success_decision(current_consecutive_successes=8, required_successes=10)
    accepted = trial_success_decision(current_consecutive_successes=9, required_successes=10)

    assert pending.consecutive_successes == 9
    assert pending.trial_status is None
    assert pending.acceptance_status == "not_evaluated"
    assert pending.acceptance_reason == "awaiting_required_consecutive_successes"
    assert pending.package_status is None
    assert accepted.consecutive_successes == 10
    assert accepted.trial_status == "candidate"
    assert accepted.acceptance_status == "accepted"
    assert accepted.acceptance_reason == "required_consecutive_successes_satisfied"
    assert accepted.package_status == "candidate"


def test_trial_failure_decision_freezes_package_for_review() -> None:
    decision = trial_failure_decision()

    assert decision.consecutive_successes == 0
    assert decision.trial_status == "failed"
    assert decision.acceptance_status == "needs_review"
    assert decision.acceptance_reason == "trial_assert_or_runtime_failure"
    assert decision.package_status == "frozen"


def test_require_status_reports_action_and_expected_states() -> None:
    with pytest.raises(ValueError, match="cannot approve from status 'frozen'; expected candidate"):
        require_status(package_id=7, status="frozen", expected={"candidate"}, action="approve")


@pytest.mark.parametrize(
    ("package_status", "success_count", "checkpoint_action", "should_open", "action"),
    [
        ("approved", 9, None, False, None),
        ("approved", 10, None, True, "llm_review_due"),
        ("approved", 10, "llm_review_due", False, None),
        ("candidate", 10, None, False, None),
        ("autonomous", 10, None, False, None),
        ("finalized", 10, None, False, None),
    ],
)
def test_documented_production_checkpoint_transitions(
    package_status: str,
    success_count: int,
    checkpoint_action: str | None,
    should_open: bool,
    action: str | None,
) -> None:
    decision = production_checkpoint_decision(
        package_status=package_status,
        production_success_count=success_count,
        threshold=10,
        checkpoint_action=checkpoint_action,
    )

    assert decision.should_open_review is should_open
    assert decision.action == action


def test_documented_package_review_transitions() -> None:
    approved = _Package()
    approve_package(approved, review_note="ok", approved_git_commit="abc")
    assert approved.status == "approved"
    assert approved.review_note == "ok"
    assert approved.approved_git_commit == "abc"
    assert approved.reviewed_at is not None
    assert approved.approved_at == approved.reviewed_at
    assert approved.failure_summary_json is None

    frozen = _Package()
    freeze_package(frozen, failure_summary={"reason": "drift"})
    assert frozen.status == "frozen"
    assert frozen.failure_summary_json == {"reason": "drift"}

    refused = _Package(failure_summary_json={"reason": "assertion"})
    reject_package(refused, review_note="no")
    assert refused.status == "refused"
    assert refused.review_note == "no"
    assert refused.failure_summary_json is None

    finalized = _Package(status="approved")
    finalize_package(finalized)
    assert finalized.status == "finalized"

    rewritten = _Package(status="frozen", failure_summary_json={"reason": "assertion"})
    assert mark_package_rewrite_in_progress(rewritten, rewrite_package_id=12) is True
    assert rewritten.status == "refused"
    assert rewritten.review_note == "rewritten by site AI package 12"
    assert rewritten.failure_summary_json is None


def test_mark_package_rewrite_in_progress_clears_temporary_failure_evidence() -> None:
    package = _Package(failure_summary_json={"reason": "assertion"})

    cleared = mark_package_rewrite_in_progress(package, rewrite_package_id=12)

    assert cleared is True
    assert package.status == "refused"
    assert package.review_note == "rewritten by site AI package 12"
    assert package.failure_summary_json is None


class _Package:
    def __init__(self, *, status: str = "candidate", failure_summary_json: dict[str, object] | None = None) -> None:
        self.status = status
        self.reviewed_at = None
        self.approved_at = None
        self.review_note = None
        self.approved_git_commit = None
        self.failure_summary_json = failure_summary_json
