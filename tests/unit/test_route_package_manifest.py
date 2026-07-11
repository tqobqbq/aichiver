from __future__ import annotations

import json

import pytest

from webarchiver.route_packages.manifest import (
    MANIFEST_FILENAME,
    RoutePackageManifestError,
    ensure_default_manifest,
    load_manifest,
)


def test_ensure_default_manifest_writes_script_identity_including_zero(tmp_path) -> None:
    package_dir = tmp_path / "scripts" / "site_packages" / "0"

    manifest = ensure_default_manifest(
        package_dir,
        apex_domain_id=7,
        script_id=0,
    )

    payload = json.loads((package_dir / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert manifest.manifest_version == 1
    assert manifest.package_kind == "route_package"
    assert manifest.apex_domain_id == 7
    assert manifest.script_id == 0
    assert payload["script_id"] == 0
    assert manifest.entrypoints == {"router": "router.py"}
    assert manifest.capabilities == ["route_url"]


def test_load_manifest_rejects_router_entrypoint_other_than_router_py(tmp_path) -> None:
    package_dir = tmp_path / "scripts" / "site_packages" / "10"
    package_dir.mkdir(parents=True)
    (package_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "package_kind": "route_package",
                "script_id": 10,
                "entrypoints": {"router": "other.py"},
                "capabilities": ["route_url"],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RoutePackageManifestError, match="entrypoints.router must be router.py"):
        load_manifest(package_dir, expected_script_id=10)


def test_load_manifest_requires_route_url_capability(tmp_path) -> None:
    package_dir = tmp_path / "scripts" / "site_packages" / "10"
    package_dir.mkdir(parents=True)
    (package_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "package_kind": "route_package",
                "script_id": 10,
                "entrypoints": {"router": "router.py"},
                "capabilities": [],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RoutePackageManifestError, match="capabilities must include route_url"):
        load_manifest(package_dir, expected_script_id=10)


def test_load_manifest_rejects_script_id_mismatch(tmp_path) -> None:
    package_dir = tmp_path / "scripts" / "site_packages" / "0"
    package_dir.mkdir(parents=True)
    (package_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "manifest_version": 1,
                "package_kind": "route_package",
                "script_id": 1,
                "entrypoints": {"router": "router.py"},
                "capabilities": ["route_url"],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RoutePackageManifestError, match="manifest script_id does not match route package script_id"):
        load_manifest(package_dir, expected_script_id=0)
