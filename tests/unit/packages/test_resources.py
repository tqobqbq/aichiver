from __future__ import annotations

from pathlib import Path
import stat

import pytest

from aichiver.config import Settings
from aichiver.packages.layout import PackageLayout, default_package_layout
from aichiver.paths import DEFAULT_PROJECT_ROOT


def test_default_layout_uses_the_supplied_application_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configured_scripts = DEFAULT_PROJECT_ROOT / "configured-package-scripts"
    settings = Settings(
        _env_file=None, scripts_root=str(configured_scripts), site_ai_package_store_root=str(tmp_path / "state"),
    )
    monkeypatch.setattr(
        "aichiver.config.get_settings", lambda: pytest.fail("explicit settings must not consult global configuration"),
    )

    layout = default_package_layout(settings)

    assert layout.state_root == tmp_path / "state"
    assert layout.default_package_root == configured_scripts / "site_packages" / "0"


def test_package_resources_are_private_and_durable(tmp_path: Path) -> None:
    layout = PackageLayout(tmp_path / "state", tmp_path / "package-0")
    root = layout.package_resources(-7)
    (root / "state.bin").write_bytes(b"durable-state")

    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert layout.package_resources(-7) == root
    assert (root / "state.bin").read_bytes() == b"durable-state"
