from pathlib import Path

import webarchiver.db.enums as enums


ROOT = Path(__file__).resolve().parents[2]


def test_multi_user_auth_helper_modules_are_removed() -> None:
    assert not (ROOT / "src/webarchiver/auth/password_auth.py").exists()
    assert not (ROOT / "src/webarchiver/auth/permissions.py").exists()
    assert not (ROOT / "src/webarchiver/auth/tokens.py").exists()


def test_identity_enums_are_removed() -> None:
    assert not hasattr(enums, "UserLevel")
    assert not hasattr(enums, "WorkspaceRole")
    assert not hasattr(enums, "TokenKind")
