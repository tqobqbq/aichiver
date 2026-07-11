from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.db.bootstrap import ensure_default_route_script_registration, ensure_seed_script_registration
from webarchiver.db.enums import ScriptStatus


def test_seed_script_registration_creates_trial_script_inactive_until_reviewed() -> None:
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None

    row = ensure_seed_script_registration(db, "/scripts/domain/example_com.py")

    assert row.script_path == "/scripts/domain/example_com.py"
    assert row.status == ScriptStatus.TRIAL
    assert row.is_active is False
    db.add.assert_called_once_with(row)
    db.commit.assert_called_once_with()
    db.refresh.assert_called_once_with(row)


def test_seed_script_registration_deactivates_existing_unreviewed_seed_script() -> None:
    db = MagicMock()
    row = SimpleNamespace(is_active=True, reviewed_at=None)
    db.query.return_value.filter.return_value.one_or_none.return_value = row

    result = ensure_seed_script_registration(db, "/scripts/domain/example_com.py")

    assert result is row
    assert row.is_active is False
    db.commit.assert_called_once_with()


def test_seed_script_registration_preserves_reviewed_seed_script_activation() -> None:
    db = MagicMock()
    row = SimpleNamespace(is_active=True, reviewed_at=datetime(2026, 5, 12, tzinfo=UTC))
    db.query.return_value.filter.return_value.one_or_none.return_value = row

    result = ensure_seed_script_registration(db, "/scripts/domain/example_com.py")

    assert result is row
    assert row.is_active is True
    db.commit.assert_not_called()


def test_default_route_registration_is_idempotent_for_canonical_zero_row(tmp_path) -> None:
    script_path = str(tmp_path / "site_packages" / "0" / "0.py")
    row = SimpleNamespace(id=0, script_path=script_path, status=ScriptStatus.ACTIVE, is_active=True)
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = row

    first = ensure_default_route_script_registration(db, tmp_path)
    second = ensure_default_route_script_registration(db, tmp_path)

    assert first is row
    assert second is row
    assert row.id == 0
    assert row.script_path == script_path
    db.add.assert_not_called()


def test_default_route_registration_fails_closed_when_zero_id_has_another_path(tmp_path) -> None:
    row = SimpleNamespace(id=0, script_path="/scripts/site_packages/99/0.py", status=ScriptStatus.ACTIVE, is_active=True)
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = row

    with pytest.raises(RuntimeError, match="script id 0"):
        ensure_default_route_script_registration(db, tmp_path)

    assert row.script_path == "/scripts/site_packages/99/0.py"
    db.commit.assert_not_called()


def test_default_route_registration_never_rekeys_nonzero_path_owner(tmp_path) -> None:
    row = SimpleNamespace(
        id=17,
        script_path=str(tmp_path / "site_packages" / "0" / "0.py"),
        status=ScriptStatus.TRIAL,
        is_active=False,
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.side_effect = [None, row]

    with pytest.raises(RuntimeError, match="already registered to script id 17"):
        ensure_default_route_script_registration(db, tmp_path)

    assert row.id == 17
    assert row.status == ScriptStatus.TRIAL
    assert row.is_active is False
    db.commit.assert_not_called()
