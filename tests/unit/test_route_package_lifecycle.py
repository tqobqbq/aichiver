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


def test_trial_success_decision_promotes_only_after_required_streak() -> None:
    pending = trial_success_decision(current_consecutive_successes=8, required_successes=10)
    accepted = trial_success_decision(current_consecutive_successes=9, required_successes=10)

    assert pending.consecutive_successes == 9
    assert pending.trial_status is None
    assert pending.acceptance_status == "not_evaluated"
    assert pending.package_status is None
    assert accepted.consecutive_successes == 10
    assert accepted.trial_status == "candidate"
    assert accepted.acceptance_status == "accepted"
    assert accepted.package_status == "candidate"


def test_trial_failure_decision_freezes_package_for_review() -> None:
    decision = trial_failure_decision()

    assert decision.consecutive_successes == 0
    assert decision.trial_status == "failed"
    assert decision.acceptance_status == "needs_review"
    assert decision.package_status == "frozen"


def test_require_status_reports_action_and_expected_states() -> None:
    with pytest.raises(ValueError, match="cannot approve from status 'frozen'; expected candidate"):
        require_status(package_id=7, status="frozen", expected={"candidate"}, action="approve")


def test_production_checkpoint_opens_review_once_at_threshold() -> None:
    due = production_checkpoint_decision(
        package_status="approved",
        production_success_count=10,
        threshold=10,
        checkpoint_action=None,
    )
    already_pending = production_checkpoint_decision(
        package_status="approved",
        production_success_count=10,
        threshold=10,
        checkpoint_action="llm_review_due",
    )

    assert due.should_open_review is True
    assert due.action == "llm_review_due"
    assert already_pending.should_open_review is False
    assert already_pending.action is None


def test_package_review_transitions_are_generic_state_mutations() -> None:
    package = _Package()

    approve_package(package, review_note="ok", approved_git_commit="abc")
    assert package.status == "approved"
    assert package.review_note == "ok"
    assert package.approved_git_commit == "abc"
    assert package.reviewed_at is not None
    assert package.approved_at == package.reviewed_at
    assert package.failure_summary_json is None

    freeze_package(package, failure_summary={"reason": "drift"})
    assert package.status == "frozen"
    assert package.failure_summary_json == {"reason": "drift"}

    reject_package(package, review_note="no")
    assert package.status == "refused"
    assert package.review_note == "no"
    assert package.failure_summary_json is None

    finalize_package(package)
    assert package.status == "finalized"


def test_mark_package_rewrite_in_progress_clears_temporary_failure_evidence() -> None:
    package = _Package(failure_summary_json={"reason": "assertion"})

    cleared = mark_package_rewrite_in_progress(package, rewrite_package_id=12)

    assert cleared is True
    assert package.status == "refused"
    assert package.review_note == "rewritten by site AI package 12"
    assert package.failure_summary_json is None


class _Package:
    def __init__(self, *, failure_summary_json: dict[str, object] | None = None) -> None:
        self.status = "candidate"
        self.reviewed_at = None
        self.approved_at = None
        self.review_note = None
        self.approved_git_commit = None
        self.failure_summary_json = failure_summary_json
