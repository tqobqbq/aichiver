from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any


MANIFEST_FILENAME = "manifest.json"


class RoutePackageManifestError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RoutePackageManifest:
    manifest_version: int
    package_kind: str
    script_id: int
    entrypoints: dict[str, str]
    capabilities: list[str]
    apex_domain_id: int | None = None


def ensure_default_manifest(
    package_dir: Path,
    *,
    apex_domain_id: int,
    script_id: int,
) -> RoutePackageManifest:
    package_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = package_dir / MANIFEST_FILENAME
    if not manifest_path.exists():
        payload = {
            "manifest_version": 1,
            "package_kind": "route_package",
            "apex_domain_id": apex_domain_id,
            "script_id": script_id,
            "entrypoints": {"router": "router.py"},
            "capabilities": ["route_url"],
        }
        manifest_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return load_manifest(package_dir, expected_script_id=script_id)


def load_manifest(package_dir: Path, *, expected_script_id: int | None = None) -> RoutePackageManifest:
    manifest_path = package_dir / MANIFEST_FILENAME
    script_label = expected_script_id if expected_script_id is not None else package_dir.name
    if not manifest_path.exists():
        raise RoutePackageManifestError(
            f"route package manifest does not exist: scripts/site_packages/{script_label}/{MANIFEST_FILENAME}"
        )

    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RoutePackageManifestError(f"route package manifest is invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise RoutePackageManifestError("route package manifest must be a JSON object")

    manifest = _manifest_from_payload(payload)
    if expected_script_id is not None and manifest.script_id != expected_script_id:
        raise RoutePackageManifestError("manifest script_id does not match route package script_id")
    if manifest.manifest_version != 1:
        raise RoutePackageManifestError("manifest_version must be 1")
    if manifest.package_kind != "route_package":
        raise RoutePackageManifestError("package_kind must be route_package")
    if manifest.entrypoints.get("router") != "router.py":
        raise RoutePackageManifestError("entrypoints.router must be router.py")
    if "route_url" not in manifest.capabilities:
        raise RoutePackageManifestError("capabilities must include route_url")
    return manifest


def _manifest_from_payload(payload: dict[str, Any]) -> RoutePackageManifest:
    entrypoints = payload.get("entrypoints")
    capabilities = payload.get("capabilities")
    if not isinstance(entrypoints, dict):
        raise RoutePackageManifestError("entrypoints must be an object")
    if not isinstance(capabilities, list) or not all(isinstance(item, str) for item in capabilities):
        raise RoutePackageManifestError("capabilities must be a list of strings")
    try:
        manifest_version = int(payload["manifest_version"])
        script_id = _non_negative_script_id(payload["script_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RoutePackageManifestError("manifest_version and script_id are required integers") from exc

    apex_domain_id = payload.get("apex_domain_id")
    if apex_domain_id is not None:
        try:
            apex_domain_id = int(apex_domain_id)
        except (TypeError, ValueError) as exc:
            raise RoutePackageManifestError("apex_domain_id must be an integer when present") from exc

    return RoutePackageManifest(
        manifest_version=manifest_version,
        package_kind=str(payload.get("package_kind", "")),
        apex_domain_id=apex_domain_id,
        script_id=script_id,
        entrypoints={str(key): str(value) for key, value in entrypoints.items()},
        capabilities=list(capabilities),
    )


def _non_negative_script_id(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("script_id must be an integer")
    script_id = int(value)
    if script_id < 0:
        raise ValueError("script_id must be non-negative")
    return script_id
