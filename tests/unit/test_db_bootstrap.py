from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.db.bootstrap import ensure_seed_script_registration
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
