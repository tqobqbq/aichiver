from webarchiver.auth.permissions import can_manage_high_risk, can_submit_jobs, can_use_ai
from webarchiver.db.enums import UserLevel


def test_only_manager_or_admin_can_manage_high_risk() -> None:
    assert not can_manage_high_risk(UserLevel.VIEWER)
    assert not can_manage_high_risk(UserLevel.ANALYST)
    assert can_manage_high_risk(UserLevel.MANAGER)
    assert can_manage_high_risk(UserLevel.ADMIN)


def test_analyst_can_use_ai() -> None:
    assert can_use_ai(UserLevel.ANALYST)
    assert not can_use_ai(UserLevel.OPERATOR)


def test_operator_can_submit_jobs() -> None:
    assert can_submit_jobs(UserLevel.OPERATOR)
