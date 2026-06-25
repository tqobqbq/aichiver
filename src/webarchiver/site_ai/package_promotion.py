from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.models import CrawlerScript
from webarchiver.site_ai.contracts import CrawlerArtifactManifest, SiteAiPackageManifest
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.package_io import (
    ensure_global_assets,
    path_is_under,
    read_json,
    remove_retired_shared_artifacts,
)
from webarchiver.site_ai.package_paths import site_package_dir, site_packages_root
from webarchiver.site_ai.path_safety import PathSafetyError, assert_no_symlinks, resolve_under


def promote_site_package_files(db: Session, *, package: Any) -> Path:
    source_dir = Path(package.package_path).expanduser().resolve(strict=False)
    target_dir = site_package_dir(int(package.apex_domain_id)).resolve(strict=False)
    if not source_dir.is_dir():
        raise SitePackageError(f"site package source does not exist: {source_dir}")
    try:
        assert_no_symlinks(source_dir, label="site package")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    if source_dir == target_dir:
        return target_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    merged_manifest = _merged_manifest(source_dir, target_dir)
    for src in sorted(p for p in source_dir.rglob("*") if p.is_file()):
        _promote_file(src, source_dir=source_dir, target_dir=target_dir, merged_manifest=merged_manifest)
    remove_retired_shared_artifacts(target_dir)
    _rewrite_script_paths_under(db, source_dir=source_dir, target_dir=target_dir)
    package.package_path = str(target_dir)
    ensure_global_assets(site_packages_root())
    return target_dir


def discard_review_package_files(*, package: Any) -> bool:
    path = Path(package.package_path).expanduser().resolve(strict=False)
    production_root = site_packages_root().resolve(strict=False)
    if not path.exists() or path_is_under(path, production_root):
        return False
    shutil.rmtree(path)
    return True


def _promote_file(
    src: Path,
    *,
    source_dir: Path,
    target_dir: Path,
    merged_manifest: SiteAiPackageManifest | None,
) -> None:
    relative = src.relative_to(source_dir)
    try:
        dest = resolve_under(target_dir, str(relative), label="promoted package file")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = src.read_bytes()
    if _is_numbered_crawler_artifact(relative) and dest.exists() and dest.read_bytes() != payload:
        raise SitePackageError(f"refusing to overwrite immutable crawler artifact: {relative}")
    if relative == Path("manifest.json") and merged_manifest is not None:
        payload = json.dumps(
            merged_manifest.model_dump(mode="json", exclude_none=True),
            indent=2,
            sort_keys=True,
        ).encode("utf-8") + b"\n"
    dest.write_bytes(payload)


def _is_numbered_crawler_artifact(relative: Path) -> bool:
    name = relative.name
    if relative.suffix == ".py" and relative.stem.isdigit():
        return True
    if name.endswith(".codec.html") and name[:-len(".codec.html")].isdigit():
        return True
    return False


def _merged_manifest(source_dir: Path, target_dir: Path) -> SiteAiPackageManifest | None:
    source_path = source_dir / "manifest.json"
    if not source_path.is_file():
        return None
    source = SiteAiPackageManifest.model_validate(read_json(source_path))
    target_path = target_dir / "manifest.json"
    if not target_path.is_file():
        return source
    target = SiteAiPackageManifest.model_validate(read_json(target_path))
    rows: dict[int, CrawlerArtifactManifest] = {}
    for row in target.crawlers:
        rows[row.script_id] = row.model_copy(update={"active": False})
    for row in source.crawlers:
        rows[row.script_id] = row.model_copy(update={"active": True})
    source.crawlers = sorted(rows.values(), key=lambda item: item.script_id)
    return source


def _rewrite_script_paths_under(db: Session, *, source_dir: Path, target_dir: Path) -> None:
    rows = db.query(CrawlerScript).all()
    for row in rows:
        old_path = Path(row.script_path).expanduser().resolve(strict=False)
        if not path_is_under(old_path, source_dir):
            continue
        relative = old_path.relative_to(source_dir)
        row.script_path = str(target_dir / relative)


__all__ = ["discard_review_package_files", "promote_site_package_files"]
