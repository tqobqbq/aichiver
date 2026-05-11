from __future__ import annotations

import json

import pytest

from webarchiver.route_packages.manifest import (
    MANIFEST_FILENAME,
    RoutePackageManifestError,
    ensure_default_manifest,
    load_manifest,
)


def test_ensure_default_manifest_writes_lightweight_package_metadata(tmp_path) -> None:
    package_dir = tmp_path / "scripts" / "10"

    manifest = ensure_default_manifest(
        package_dir,
        apex_domain_id=7,
        folder_id=10,
    )

    assert (package_dir / MANIFEST_FILENAME).exists()
    assert manifest.manifest_version == 1
    assert manifest.package_kind == "route_package"
    assert manifest.apex_domain_id == 7
    assert manifest.folder_id == 10
    assert manifest.entrypoints == {"router": "router.py"}
    assert manifest.capabilities == ["route_url"]


def test_load_manifest_rejects_router_entrypoint_other_than_router_py(tmp_path) -> None:
    package_dir = tmp_path / "scripts" / "10"
    package_dir.mkdir(parents=True)
    (package_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "package_kind": "route_package",
                "folder_id": 10,
                "entrypoints": {"router": "other.py"},
                "capabilities": ["route_url"],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RoutePackageManifestError, match="entrypoints.router must be router.py"):
        load_manifest(package_dir, expected_folder_id=10)


def test_load_manifest_requires_route_url_capability(tmp_path) -> None:
    package_dir = tmp_path / "scripts" / "10"
    package_dir.mkdir(parents=True)
    (package_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "package_kind": "route_package",
                "folder_id": 10,
                "entrypoints": {"router": "router.py"},
                "capabilities": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RoutePackageManifestError, match="capabilities must include route_url"):
        load_manifest(package_dir, expected_folder_id=10)
