from __future__ import annotations

from types import SimpleNamespace

from webarchiver.site_ai.trial_governance import compact_failure_evidence, record_trial_success


def test_record_trial_success_promotes_after_manifest_required_successes() -> None:
    package = SimpleNamespace(
        manifest_json={"trial_policy": {"required_consecutive_successes": 2}},
        consecutive_successes=1,
        status="staging",
    )
    trial = SimpleNamespace(
        executed_url_count=1,
        successful_url_count=1,
        consecutive_successes=1,
        status="running",
        acceptance_status="not_evaluated",
        acceptance_reason="awaiting_required_consecutive_successes",
    )
    db = _Db()

    result = record_trial_success(db, package=package, trial=trial)

    assert result is trial
    assert trial.executed_url_count == 2
    assert trial.successful_url_count == 2
    assert trial.consecutive_successes == 2
    assert trial.status == "candidate"
    assert trial.acceptance_status == "accepted"
    assert package.consecutive_successes == 2
    assert package.status == "candidate"
    assert db.flushed is True


def test_compact_failure_evidence_truncates_nested_values_and_holds_after_rewrite_limit() -> None:
    failure = RuntimeError("x" * 400)
    failure.failure_kind = "record_assert_fail"  # type: ignore[attr-defined]
    failure.evidence = {  # type: ignore[attr-defined]
        "detail": "y" * 500,
        "items": list(range(12)),
        "nested": {"html": "z" * 500},
    }

    payload = compact_failure_evidence(failure, rewrite_failures=5)

    assert payload["error_kind"] == "record_assert_fail"
    assert payload["reason"] == "site_ai_trial_failed"
    assert payload["next_action"] == "review_failure"
    assert payload["failure_kind"] == "record_assert_fail"
    assert payload["message"] == "x" * 300
    assert payload["action"] == "hold_for_human"
    assert payload["raw_html_included"] is False
    assert payload["evidence"]["detail"] == "y" * 300
    assert payload["evidence"]["items"] == [str(value) for value in range(10)]
    assert payload["evidence"]["nested"]["html"] == "z" * 300


class _Db:
    flushed = False

    def flush(self) -> None:
        self.flushed = True
