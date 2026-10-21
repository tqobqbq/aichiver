from __future__ import annotations

from unittest.mock import MagicMock

from aichiver.db.models import SiteAiAuthoringPolicy
from aichiver.authoring.policy import (
    AuthoringPolicy,
    AuthoringPolicyRepository,
    format_thresholds,
    parse_thresholds,
)


def test_threshold_text_round_trip() -> None:
    assert parse_thresholds("50,200,500") == (50, 200, 500)
    assert parse_thresholds(" 50, , 200,500 ") == (50, 200, 500)
    assert parse_thresholds("") == ()
    assert format_thresholds((50, 200, 500)) == "50,200,500"
    assert format_thresholds(()) == ""


def test_thresholds_have_no_arbitrary_length_or_int64_limit() -> None:
    values = (*range(1, 100), 2**80)
    assert parse_thresholds(format_thresholds(values)) == values


def test_nonzero_policy_uses_weighted_counters_and_next_threshold() -> None:
    policy = AuthoringPolicy(5, 1, (50, 200, 500), True)
    assert policy.score(package_id=1, successes=9, failures=5) == 50
    assert policy.should_author(
        package_id=1,
        successes=9,
        failures=5,
        automatic_authoring_count=0,
    ) is True
    assert policy.should_author(
        package_id=1,
        successes=9,
        failures=5,
        automatic_authoring_count=1,
    ) is False
    assert policy.threshold_for(3) is None


def test_default_package_site_selection_depends_only_on_successes() -> None:
    policy = AuthoringPolicy(5, 100, (50,), True)
    assert policy.score(package_id=0, successes=9, failures=10_000) == 45
    assert not policy.should_author(package_id=0, successes=9, failures=10_000, automatic_authoring_count=0)
    assert policy.should_author(package_id=0, successes=10, failures=10_000, automatic_authoring_count=0)


def test_repository_reads_the_singleton_row() -> None:
    db = MagicMock()
    db.get.return_value = SiteAiAuthoringPolicy(
        id=1,
        success_weight=5,
        failure_weight=1,
        thresholds="50,200,500",
        global_notes_auto=True,
    )
    assert AuthoringPolicyRepository().read(db) == AuthoringPolicy(
        5,
        1,
        (50, 200, 500),
        True,
    )


def test_repository_updates_only_supplied_policy_fields() -> None:
    policy = SiteAiAuthoringPolicy(
        id=1,
        success_weight=5,
        failure_weight=1,
        thresholds="50,200,500",
        global_notes_auto=True,
    )
    db = MagicMock()
    db.execute.return_value.scalar_one.return_value = policy

    saved = AuthoringPolicyRepository().update(
        db,
        thresholds=(),
        global_notes_auto=False,
    )

    assert saved == AuthoringPolicy(5, 1, (), False)
    assert policy.thresholds == ""
    assert policy.global_notes_auto is False
    assert policy.success_weight == 5
    assert policy.failure_weight == 1
    db.flush.assert_called_once_with()
    db.commit.assert_not_called()
