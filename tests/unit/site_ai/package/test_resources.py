from __future__ import annotations

import os
from pathlib import Path
import stat

import pytest

from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout, PackageLayoutError


def _layout(tmp_path: Path) -> PackageLayout:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    return PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )


def test_package_resources_are_private_durable_and_lifecycle_scoped(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    root = layout.ensure_package_resources(-7)
    marker = root / "state.bin"
    marker.write_bytes(b"durable-state")

    assert root == layout.package_resources(-7)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert layout.ensure_package_resources(-7) == root
    assert marker.read_bytes() == b"durable-state"
    assert layout.ensure_package_resources(0) == layout.package_resources(0)

    with pytest.raises(PackageLayoutError, match="package 0"):
        layout.discard_package_resources(0)

    with package_asset_lock(layout, -7):
        assert layout.discard_package_resources(-7) is True
        assert layout.discard_package_resources(-7) is False

    assert not os.path.lexists(root)


def test_package_resource_roots_reject_symlinks_during_use_and_cleanup(
    tmp_path: Path,
) -> None:
    layout = _layout(tmp_path)
    layout.ensure_directories()
    root = layout.package_resources(8)
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "must-not-delete"
    marker.write_text("outside", encoding="utf-8")
    root.symlink_to(outside, target_is_directory=True)

    with pytest.raises(PackageLayoutError, match="plain directory"):
        layout.ensure_package_resources(8)
    with package_asset_lock(layout, 8):
        with pytest.raises(PackageLayoutError, match="plain directory"):
            layout.discard_package_resources(8)

    assert marker.read_text(encoding="utf-8") == "outside"
