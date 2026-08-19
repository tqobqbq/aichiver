from __future__ import annotations

from aichiver.db.models import ApexCredential, ApexSession


def test_escalation_orm_uses_real_boolean_columns_without_wire_aliases() -> None:
    session_columns = ApexSession.__table__.c
    credential_columns = ApexCredential.__table__.c

    assert {"login_succeeded", "browser_floor"}.issubset(session_columns.keys())
    assert {"auth_state", "tier_floor"}.isdisjoint(session_columns.keys())
    assert "browser_login" in credential_columns.keys()
    assert "login_kind" not in credential_columns.keys()
