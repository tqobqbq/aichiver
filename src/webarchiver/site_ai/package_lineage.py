from __future__ import annotations

import json
from pathlib import Path

from webarchiver.site_ai.contracts import CrawlerArtifactManifest, SiteAiPackageManifest
from webarchiver.site_ai.errors import SitePackageError


def load_package_manifest(package_dir: Path) -> SiteAiPackageManifest:
    return SiteAiPackageManifest.model_validate(_read_json(package_dir / "manifest.json"))


def validate_package_manifest_identity(
    package_dir: Path,
    *,
    expected_script_id: int,
    expected_apex_domain_id: int,
    target_dir: Path,
) -> SiteAiPackageManifest:
    """Load a promotion manifest and bind it to its database/package destination."""
    manifest = load_package_manifest(package_dir)
    if manifest.script_id != expected_script_id:
        raise SitePackageError("manifest script_id does not match site package script_id")
    if manifest.apex_domain_id != expected_apex_domain_id:
        raise SitePackageError("manifest apex_domain_id does not match site package apex_domain_id")
    if target_dir.name != str(expected_script_id):
        raise SitePackageError("manifest script_id does not match target package directory")
    return manifest


def prune_superseded_crawler_artifacts(package_dir: Path, *, keep: int = 1, dry_run: bool = True) -> dict[str, object]:
    """Prune old superseded numbered crawler artifacts according to manifest lineage."""
    if keep < 0:
        raise ValueError("keep must be >= 0")
    manifest = load_package_manifest(package_dir)
    by_stem = {artifact_stem(c.script): c for c in manifest.crawlers}
    active = {artifact_stem(c.script) for c in manifest.crawlers if c.active}
    retained: set[str] = set(active)
    for stem in active:
        retained.update(_retained_lineage(stem, by_stem, keep))
    superseded = set().union(*(_lineage(stem, by_stem) for stem in active)) if active else set()
    prune = sorted(superseded - retained)
    files: list[str] = []
    for stem in prune:
        for path in (package_dir / f"{stem}.py", package_dir / f"{stem}.codec.html"):
            if path.exists():
                files.append(str(path))
                if not dry_run:
                    path.unlink()
    return {
        "package_dir": str(package_dir),
        "dry_run": dry_run,
        "keep": keep,
        "active": sorted(active),
        "retained": sorted(retained),
        "pruned": prune,
        "files": files,
    }


def artifact_stem(path: str) -> str:
    p = Path(path)
    name = p.name
    if name.endswith(".codec.html"):
        return name[:-len(".codec.html")]
    return p.stem


def _lineage(stem: str, crawlers: dict[str, CrawlerArtifactManifest]) -> set[str]:
    out: set[str] = set()
    seen: set[str] = set()
    current = crawlers.get(stem)
    while current is not None and current.supersedes is not None:
        parent = _stem_for_script_id(crawlers, current.supersedes)
        if parent is None or parent in seen:
            break
        out.add(parent)
        seen.add(parent)
        current = crawlers.get(parent)
    return out


def _retained_lineage(stem: str, crawlers: dict[str, CrawlerArtifactManifest], keep: int) -> set[str]:
    retained: set[str] = set()
    current = crawlers.get(stem)
    while current is not None and current.supersedes is not None and len(retained) < keep:
        parent = _stem_for_script_id(crawlers, current.supersedes)
        if parent is None or parent in retained:
            break
        retained.add(parent)
        current = crawlers.get(parent)
    return retained


def _stem_for_script_id(crawlers: dict[str, CrawlerArtifactManifest], script_id: int) -> str | None:
    for stem, crawler in crawlers.items():
        if crawler.script_id == script_id:
            return stem
    return None


def _read_json(path: Path) -> dict[str, object]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SitePackageError(f"site package file does not exist: {path}") from exc
    except json.JSONDecodeError as exc:
        raise SitePackageError(f"site package file is invalid JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise SitePackageError(f"site package file must contain a JSON object: {path}")
    return payload


__all__ = [
    "artifact_stem",
    "load_package_manifest",
    "prune_superseded_crawler_artifacts",
    "validate_package_manifest_identity",
]
