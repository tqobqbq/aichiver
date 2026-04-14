from __future__ import annotations

from webarchiver.db.enums import UserLevel


HIGH_RISK_LEVELS = {UserLevel.MANAGER, UserLevel.ADMIN}


def can_manage_high_risk(level: UserLevel) -> bool:
    return level in HIGH_RISK_LEVELS


def can_use_ai(level: UserLevel) -> bool:
    return level in {UserLevel.ANALYST, UserLevel.MANAGER, UserLevel.ADMIN}


def can_submit_jobs(level: UserLevel) -> bool:
    return level in {UserLevel.OPERATOR, UserLevel.ANALYST, UserLevel.MANAGER, UserLevel.ADMIN}
