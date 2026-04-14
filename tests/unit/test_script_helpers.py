from datetime import UTC, datetime

from webarchiver.script_helpers import TRIAL_SUCCESS_THRESHOLD, meets_trial_gate


def test_meets_trial_gate_requires_threshold_and_review() -> None:
    reviewed_at = datetime.now(UTC)
    assert not meets_trial_gate(successful_validated_trials=TRIAL_SUCCESS_THRESHOLD - 1, reviewed_at=reviewed_at)
    assert not meets_trial_gate(successful_validated_trials=TRIAL_SUCCESS_THRESHOLD, reviewed_at=None)
    assert meets_trial_gate(successful_validated_trials=TRIAL_SUCCESS_THRESHOLD, reviewed_at=reviewed_at)
