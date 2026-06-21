from __future__ import annotations

import json
import os
import re
import shutil
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.script_runtime.loader import get_script_root
from webarchiver.site_ai.contracts import (
    CrawlerArtifactManifest,
    SiteAiPackageManifest,
    TemplateContract,
    TemplateContractMeta,
    contract_meta_payload,
)
from webarchiver.site_ai.governance import create_staging_package
from webarchiver.site_ai.path_safety import PathSafetyError, assert_no_symlinks, resolve_under
from webarchiver.site_ai.review_assets import GLOBAL_ASSETS
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.canon import canon_literal
from webarchiver.site_ai.template_tree.derive import validate_spec as validate_derive_spec
from webarchiver.site_ai.template_tree.model import ASSERT_DEPTH_VALUES, Template
from webarchiver.site_ai.template_tree.plan import Plan, compile_codec_html


SITE_PACKAGES_DIRNAME = "site_packages"
SITE_AI_STAGING_DIRNAME = ".site_ai_staging"
RETIRED_SHARED_ARTIFACTS = (
    Path("contracts") / "template.json",
    Path("contracts") / "codec.html",
)
QUALITY_CASES_PATH = "quality_cases.jsonl"

_SAFE_APEX_RE = re.compile(r"[^a-z0-9.-]+")
_DEFAULT_CODEC_SOURCE_CACHE_CAPACITY = 512
_CODEC_SOURCE_CACHE_LOCK = threading.RLock()
_CODEC_SOURCE_CACHE: OrderedDict[tuple[str, int, int], str] = OrderedDict()


class SitePackageError(RuntimeError):
    pass


def site_packages_root() -> Path:
    return get_script_root() / SITE_PACKAGES_DIRNAME


def staging_packages_root() -> Path:
    """Non-production root for not-yet-approved packages.

    A sibling of ``site_packages`` (never under it). Every backend materializes a
    candidate here first; production ``site_packages/<apex_id>/`` is written only by
    :func:`promote_site_package_files` at human approval, so a rejected/discarded
    package is fully removable by :func:`discard_review_package_files` and production
    is never touched before approval.
    """
    return get_script_root() / SITE_AI_STAGING_DIRNAME


def site_package_dir(apex_domain_id: int, *, root: Path | None = None) -> Path:
    base = root or site_packages_root()
    return base / str(_positive_apex_domain_id(apex_domain_id))


def _positive_apex_domain_id(value: int) -> int:
    if isinstance(value, bool):
        raise ValueError("apex_domain_id must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("apex_domain_id must be a positive integer") from exc
    if parsed <= 0:
        raise ValueError("apex_domain_id must be a positive integer")
    return parsed


def safe_apex_folder(apex_hostname: str) -> str:
    text = str(apex_hostname or "").strip().lower().strip(".")
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    text = text.split(":", 1)[0].strip(".")
    text = _SAFE_APEX_RE.sub("-", text).strip(".-")
    if not text or text in {".", ".."} or ".." in text:
        raise ValueError("apex_hostname must resolve to a safe folder name")
    return text


def materialize_site_package(
    db: Session,
    *,
    script_id: int,
    scripts: list[str],
    codecs: list[str],
    router_path: str,
    apex_hostname: str,
    apex_domain_id: int | None = None,
    root: Path | None = None,
    round_trip_samples_by_codec: dict[str, list[dict | str]] | None = None,
    crawler_supersedes: dict[str, int] | None = None,
) -> dict[str, object]:
    """Copy agent-authored numbered ``.py`` scripts, same-number codecs, and ``router.py``
    into a staging site package. Each codec carries its own dissolved extraction contract."""
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise LookupError(f"script not found: {script_id}")
    if apex_domain_id is None:
        raise SitePackageError("apex_domain_id is required for site package materialization")
    if not scripts:
        raise SitePackageError("at least one authored script is required")
    if not codecs:
        raise SitePackageError("at least one authored codec is required")

    if root is not None:
        try:
            assert_no_symlinks(root, label="site package root")
            package_dir = resolve_under(root, str(_positive_apex_domain_id(apex_domain_id)), label="site package dir")
        except PathSafetyError as exc:
            raise SitePackageError(str(exc)) from exc
    else:
        package_dir = site_package_dir(apex_domain_id).resolve(strict=False)
    try:
        assert_no_symlinks(package_dir, label="site package")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    _ensure_package_dirs(package_dir)

    script_sources: list[Path] = []
    for source in scripts:
        source_path = Path(source).expanduser().resolve(strict=False)
        if not source_path.is_file():
            raise FileNotFoundError(f"authored script not found: {source}")
        script_sources.append(source_path)
    codec_sources = _authored_codec_sources(script_sources, codecs)
    explicit_supersedes = _normalize_crawler_supersedes(script_sources, crawler_supersedes or {})
    if isinstance(db, Session) and len(explicit_supersedes) > 1:
        raise SitePackageError("package governance accepts one superseded crawler per materialization")

    route_scripts: list[dict[str, object]] = []
    crawler_manifest: list[CrawlerArtifactManifest] = []
    templates_by_stem: dict[str, Template] = {}
    for index, source_path in enumerate(script_sources):
        try:
            dest = resolve_under(package_dir, source_path.name, label="package script")
        except PathSafetyError as exc:
            raise SitePackageError(str(exc)) from exc
        _write_text(dest, source_path.read_text(encoding="utf-8"))
        if index == 0:
            script.script_path = str(dest)
            db.flush()
            row = script
        else:
            row = _script_for_path(db, str(dest))
        codec_rel = _codec_relative_for_script(source_path.name)
        codec_template = _prepare_codec_template(
            from_codec_html(codec_sources[source_path.stem].read_text(encoding="utf-8")),
            apex_hostname=apex_hostname,
        )
        codec_html = to_codec_html(codec_template)
        codec_plan = compile_codec_html(codec_html)
        samples = _samples_for_codec(codec_rel, round_trip_samples_by_codec)
        if not samples:
            raise SitePackageError(f"missing round-trip samples for {codec_rel}")
        _validate_codec_round_trip_samples(codec_plan, samples, label=str(codec_rel))
        templates_by_stem[source_path.stem] = codec_template
        _write_text(package_dir / codec_rel, codec_html)
        route_scripts.append({
            "script_id": row.id,
            "script_path": str(dest),
            "package_relative_path": source_path.name,
            "codec_relative_path": str(codec_rel),
        })
        crawler_manifest.append(CrawlerArtifactManifest(
            script_id=int(row.id),
            script=source_path.name,
            codec=str(codec_rel),
            supersedes=explicit_supersedes.get(source_path.stem),
        ))
    _infer_crawler_supersedes(package_dir, apex_domain_id, crawler_manifest)
    primary_script_id = int(route_scripts[0]["script_id"])

    _write_text(package_dir / "router.py", Path(router_path).read_text(encoding="utf-8"))
    _assert_numbered_bijection(package_dir)
    governance_template = _governance_template_for_materialize(crawler_manifest, templates_by_stem)
    if governance_template is None:
        raise SitePackageError("at least one authored crawler is required")

    manifest = SiteAiPackageManifest(
        apex_hostname=apex_hostname,
        apex_domain_id=apex_domain_id,
        script_id=primary_script_id,
        crawlers=crawler_manifest,
        status="staging",
        entrypoints={"router": "router.py"},
    )
    _write_json(package_dir / "manifest.json", manifest.model_dump(mode="json", exclude_none=True))
    _ensure_text(package_dir / QUALITY_CASES_PATH, "")
    _write_text(package_dir / "scripts" / "migrations.py", _migrations_source())
    _write_text(package_dir / "scripts" / "autonomous_daemon.py", _autonomous_daemon_source())
    _ensure_text(package_dir / "notes" / "local_notes.md", "# Local notes\n")
    _ensure_text(package_dir / "notes" / "route_notes.md", "# Route notes\n")
    _ensure_text(package_dir / "notes" / "known_failures.md", "# Known failures\n")
    _ensure_text(package_dir / "prompts" / "local_prompt.md", "# Local prompt\n")
    _ensure_text(package_dir / "reviews" / "review_history.jsonl", "")
    _ensure_global_assets(root or site_packages_root())

    site_package = trial_run = None
    if isinstance(db, Session):
        change_plan = governance_template.meta.get("change_plan")
        site_package, trial_run = create_staging_package(
            db,
            apex_domain_id=apex_domain_id,
            apex_hostname=safe_apex_folder(apex_hostname),
            script_id=primary_script_id,
            package_dir=package_dir,
            manifest=manifest,
            template_meta=governance_template.meta,
            change_plan=change_plan if isinstance(change_plan, dict) else {},
        )
        db.flush()
    return {
        "script_id": primary_script_id,
        "site_package_id": site_package.id if site_package is not None else None,
        "trial_run_id": trial_run.id if trial_run is not None else None,
        "folder_id": apex_domain_id,
        "package_kind": "site_ai_apex_package",
        "apex_hostname": safe_apex_folder(apex_hostname),
        "folder_path": str(package_dir),
        "script_path": str(route_scripts[0]["script_path"]),
        "route_scripts": route_scripts,
        "router_path": str(package_dir / "router.py"),
        "codec_path": str(package_dir / route_scripts[0]["codec_relative_path"]),
        "codec_paths": [str(package_dir / item["codec_relative_path"]) for item in route_scripts],
        "manifest_path": str(package_dir / "manifest.json"),
    }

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
    # Merge into production: router.py / manifest.json may be repointed, but numbered
    # crawler artifacts are immutable. A changed crawler is a new N.py + N.codec.html.
    target_dir.mkdir(parents=True, exist_ok=True)
    merged_manifest = _merged_manifest(source_dir, target_dir)
    for src in sorted(p for p in source_dir.rglob("*") if p.is_file()):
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
            payload = json.dumps(merged_manifest.model_dump(mode="json", exclude_none=True), indent=2, sort_keys=True).encode("utf-8") + b"\n"
        dest.write_bytes(payload)
    _remove_retired_shared_artifacts(target_dir)
    _rewrite_script_paths_under(db, source_dir=source_dir, target_dir=target_dir)
    package.package_path = str(target_dir)
    _ensure_global_assets(site_packages_root())
    return target_dir


def discard_review_package_files(*, package: Any) -> bool:
    path = Path(package.package_path).expanduser().resolve(strict=False)
    production_root = site_packages_root().resolve(strict=False)
    if not path.exists() or _path_is_under(path, production_root):
        return False
    shutil.rmtree(path)
    return True


def migrate_package_to_codec(package_dir: Path, *, captures_by_script: dict[str, list[dict | str]] | None = None) -> dict:
    """Backfill a legacy package by writing one same-number codec per numbered crawler.

    The retired shared ``contracts/template.json`` format lacks canonical/residual,
    volatile, derive, and per-route evidence. Migration therefore always re-induces
    each crawler from historical captures grouped by routed script.
    """
    scripts = _numbered_script_paths(package_dir)
    if not scripts:
        raise SitePackageError("cannot migrate package without numbered crawler scripts")
    if captures_by_script is None:
        raise SitePackageError("package migration requires per-crawler historical captures")
    written: list[str] = []
    templates = _induce_migration_templates(scripts, captures_by_script)
    for script in scripts:
        payload = to_codec_html(templates[script.stem])
        codec = script.with_suffix(".codec.html")
        if codec.exists() and codec.read_text(encoding="utf-8") != payload:
            raise SitePackageError(f"refusing to overwrite immutable crawler codec: {codec.name}")
        _write_text(codec, payload)
        written.append(str(codec))
    _assert_numbered_bijection(package_dir)
    manifest = _backfill_migration_manifest(package_dir, scripts)
    _remove_retired_shared_artifacts(package_dir)
    primary = templates[scripts[0].stem]
    return {
        "package_dir": str(package_dir),
        "extraction_engine": "codec",
        "record_type": primary.meta["record_schema"]["record_type"],
        "required_fields": primary.meta["record_schema"]["required_fields"],
        "codec_paths": written,
        "manifest_path": str(package_dir / "manifest.json"),
        "crawler_count": len(manifest.crawlers),
    }


def _induce_migration_templates(scripts: list[Path], captures_by_script: dict[str, list[dict | str]]) -> dict[str, Template]:
    from webarchiver.site_ai.template_tree.induce import induce

    out: dict[str, Template] = {}
    for script in scripts:
        samples = _migration_samples_for_script(script, captures_by_script)
        if len(samples) < 2:
            raise SitePackageError(f"migration requires at least two historical captures for {script.name}")
        induced = induce(samples)
        if not induced:
            raise SitePackageError(f"could not induce codec for {script.name} from historical captures")
        template = _prepare_codec_template(induced[0], apex_hostname=None)
        _validate_codec_round_trip_samples(template, samples, label=script.name)
        out[script.stem] = template
    return out


def _migration_samples_for_script(script: Path, captures_by_script: dict[str, list[dict | str]]) -> list[dict | str]:
    for key in (script.name, script.stem, str(script)):
        samples = captures_by_script.get(key)
        if samples is not None:
            return samples
    raise SitePackageError(f"missing historical captures for {script.name}")


def _backfill_migration_manifest(package_dir: Path, scripts: list[Path]) -> SiteAiPackageManifest:
    path = package_dir / "manifest.json"
    payload = _read_json(path) if path.is_file() else {}
    existing = _manifest_or_none(payload)
    old_crawlers = _existing_crawlers_by_artifact(payload)
    crawlers: list[CrawlerArtifactManifest] = []
    for index, script in enumerate(scripts):
        old = old_crawlers.get(script.name) or old_crawlers.get(f"{script.stem}.codec.html")
        script_id = (
            old.script_id
            if old is not None
            else _migration_script_id(script, payload, primary=(index == 0))
        )
        crawlers.append(CrawlerArtifactManifest(
            script_id=script_id,
            script=script.name,
            codec=f"{script.stem}.codec.html",
            supersedes=old.supersedes if old is not None else None,
            active=True,
        ))
    if existing is not None:
        manifest = existing.model_copy(update={
            "script_id": existing.script_id if existing.script_id is not None else crawlers[0].script_id,
            "crawlers": crawlers,
            "entrypoints": {**existing.entrypoints, "router": existing.entrypoints.get("router", "router.py")},
        })
    else:
        manifest = SiteAiPackageManifest(
            apex_hostname=_migration_apex_hostname(package_dir, payload),
            apex_domain_id=_migration_apex_domain_id(package_dir, payload),
            script_id=crawlers[0].script_id,
            crawlers=crawlers,
            status="approved",
            entrypoints={"router": "router.py"},
        )
    _write_json(path, manifest.model_dump(mode="json", exclude_none=True))
    return manifest


def _manifest_or_none(payload: dict[str, object]) -> SiteAiPackageManifest | None:
    if not payload:
        return None
    try:
        return SiteAiPackageManifest.model_validate(payload)
    except Exception:
        return None


def _existing_crawlers_by_artifact(payload: dict[str, object]) -> dict[str, CrawlerArtifactManifest]:
    rows = payload.get("crawlers")
    if not isinstance(rows, list):
        return {}
    out: dict[str, CrawlerArtifactManifest] = {}
    for row in rows:
        try:
            crawler = CrawlerArtifactManifest.model_validate(row)
        except Exception:
            continue
        out[crawler.script] = crawler
        out[crawler.codec] = crawler
    return out


def _migration_script_id(script: Path, payload: dict[str, object], *, primary: bool) -> int:
    if primary:
        try:
            value = int(payload.get("script_id"))
            if value >= 0:
                return value
        except (TypeError, ValueError):
            pass
    try:
        return int(script.stem)
    except ValueError:
        return 0


def _migration_apex_hostname(package_dir: Path, payload: dict[str, object]) -> str:
    for key in ("apex_hostname", "apex"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return package_dir.name or "migrated-package"


def _migration_apex_domain_id(package_dir: Path, payload: dict[str, object]) -> int | None:
    raw = payload.get("apex_domain_id")
    try:
        parsed = int(raw)
        if parsed > 0:
            return parsed
    except (TypeError, ValueError):
        pass
    try:
        parsed = int(package_dir.name)
        return parsed if parsed > 0 else None
    except ValueError:
        return None


def _samples_for_codec(codec_rel: Path, samples_by_codec: dict[str, list[dict | str]] | None) -> list[dict | str]:
    if not samples_by_codec:
        return []
    for key in (codec_rel.name, _artifact_stem(codec_rel.name), codec_rel.stem, str(codec_rel)):
        samples = samples_by_codec.get(key)
        if samples is not None:
            return samples
    return []


def _validate_codec_round_trip_samples(template: Template | Plan, samples: list[dict | str], *, label: str) -> None:
    from webarchiver.site_ai.template_tree import assert_extract, render
    from webarchiver.site_ai.template_tree.residual import residual_round_trip_equal

    for index, sample in enumerate(samples):
        html = _sample_html(sample)
        if not html.strip():
            raise SitePackageError(f"round-trip sample {index} for {label} is empty")
        result = assert_extract(template, html)
        if result.status != "ok":
            raise SitePackageError(f"codec round-trip sample {index} for {label} failed status {result.status}")
        rendered = render(template, result.extracted)
        if not residual_round_trip_equal(rendered, html, result.residual, result.masks):
            raise SitePackageError(f"codec round-trip sample {index} for {label} did not reconstruct masked byte-exact")


def _sample_html(sample: dict | str) -> str:
    if isinstance(sample, str):
        return sample
    if isinstance(sample, dict):
        return str(sample.get("html") or sample.get("raw_html") or "")
    return ""


def prune_superseded_crawler_artifacts(package_dir: Path, *, keep: int = 1, dry_run: bool = True) -> dict[str, object]:
    """Prune old superseded numbered crawler artifacts according to manifest lineage (§5.5).

    Active crawlers listed in ``manifest.crawlers`` are never removed. For each active
    crawler chain, keep the nearest ``keep`` superseded ancestors and prune older
    ancestors that are also present in the manifest. ``dry_run`` returns the exact
    candidate files without unlinking them.
    """
    if keep < 0:
        raise ValueError("keep must be >= 0")
    manifest = load_package_manifest(package_dir)
    by_stem = {_artifact_stem(c.script): c for c in manifest.crawlers}
    active = {_artifact_stem(c.script) for c in manifest.crawlers if c.active}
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


def load_package_manifest(package_dir: Path) -> SiteAiPackageManifest:
    return SiteAiPackageManifest.model_validate(_read_json(package_dir / "manifest.json"))


def load_template_contract(package_dir: Path, *, script_path: str | Path) -> TemplateContract:
    return TemplateContract.from_template(load_codec(package_dir, script_path=script_path))


def load_codec(package_dir: Path, *, script_path: str | Path) -> Plan:
    """Load and compile the routed crawler's codec artifact as a content-hash Plan."""
    src = _codec_source(package_dir, script_path=script_path)
    return compile_codec_html(_read_codec_source_cached(src))


def clear_codec_source_cache() -> None:
    with _CODEC_SOURCE_CACHE_LOCK:
        _CODEC_SOURCE_CACHE.clear()


def codec_source_cache_info() -> dict[str, object]:
    with _CODEC_SOURCE_CACHE_LOCK:
        return {
            "capacity": _codec_source_cache_capacity(),
            "size": len(_CODEC_SOURCE_CACHE),
            "paths": [key[0] for key in _CODEC_SOURCE_CACHE],
        }


def _read_codec_source_cached(path: Path) -> str:
    resolved = path.expanduser().resolve(strict=False)
    stat = resolved.stat()
    key = (str(resolved), stat.st_mtime_ns, stat.st_size)
    capacity = _codec_source_cache_capacity()
    if capacity <= 0:
        return resolved.read_text(encoding="utf-8")
    with _CODEC_SOURCE_CACHE_LOCK:
        cached = _CODEC_SOURCE_CACHE.get(key)
        if cached is not None:
            _CODEC_SOURCE_CACHE.move_to_end(key)
            return cached
    source = resolved.read_text(encoding="utf-8")
    with _CODEC_SOURCE_CACHE_LOCK:
        cached = _CODEC_SOURCE_CACHE.get(key)
        if cached is not None:
            _CODEC_SOURCE_CACHE.move_to_end(key)
            return cached
        for old_key in list(_CODEC_SOURCE_CACHE):
            if old_key[0] == key[0]:
                del _CODEC_SOURCE_CACHE[old_key]
        _CODEC_SOURCE_CACHE[key] = source
        _CODEC_SOURCE_CACHE.move_to_end(key)
        while len(_CODEC_SOURCE_CACHE) > capacity:
            _CODEC_SOURCE_CACHE.popitem(last=False)
    return source


def _codec_source_cache_capacity() -> int:
    try:
        value = int(os.environ.get("WEBARCHIVER_CODEC_SOURCE_CACHE_SIZE", "") or _DEFAULT_CODEC_SOURCE_CACHE_CAPACITY)
    except ValueError:
        return _DEFAULT_CODEC_SOURCE_CACHE_CAPACITY
    return max(0, value)


def _prepare_codec_template(template: Template, *, apex_hostname: str | None) -> Template:
    _validate_embedded_align(template)
    template.meta = derive_codec_meta(template, apex_hostname=apex_hostname or template.meta.get("apex_hostname"))
    try:
        meta = TemplateContractMeta.model_validate(contract_meta_payload(template.meta))
    except ValidationError as exc:
        raise SitePackageError(f"invalid codec contract meta: {exc}") from exc
    _validate_codec_governance(template, meta)
    return template


def _codec_source(package_dir: Path, *, script_path: str | Path) -> Path:
    package_dir = package_dir.expanduser().resolve(strict=False)
    codec = package_dir / _codec_relative_for_script(_script_relative_to_package(package_dir, script_path))
    if codec.is_file():
        return codec
    raise SitePackageError(f"crawler codec not found: {codec}")


def _script_relative_to_package(package_dir: Path, script_path: str | Path) -> Path:
    raw = Path(script_path).expanduser()
    path = raw.resolve(strict=False) if raw.is_absolute() else (package_dir / raw).resolve(strict=False)
    try:
        return path.relative_to(package_dir)
    except ValueError as exc:
        raise SitePackageError(f"crawler script path escapes package root: {script_path}") from exc


def _codec_relative_for_script(script_relative: str | Path) -> Path:
    rel = Path(script_relative)
    if rel.suffix != ".py" or not rel.stem.isdigit():
        raise SitePackageError(f"crawler script must be numbered N.py: {script_relative}")
    return rel.with_name(f"{rel.stem}.codec.html")


def _authored_codec_sources(script_sources: list[Path], codecs: list[str]) -> dict[str, Path]:
    script_stems = {source.stem for source in script_sources}
    out: dict[str, Path] = {}
    for codec in codecs:
        path = Path(codec).expanduser().resolve(strict=False)
        if not path.is_file():
            raise FileNotFoundError(f"authored codec not found: {codec}")
        name = path.name
        if not name.endswith(".codec.html") or not name[:-len(".codec.html")].isdigit():
            raise SitePackageError(f"crawler codec must be numbered N.codec.html: {codec}")
        stem = name[:-len(".codec.html")]
        if stem not in script_stems:
            raise SitePackageError(f"authored codec has no matching numbered script: {name}")
        if stem in out:
            raise SitePackageError(f"duplicate authored codec for crawler {stem}: {codec}")
        out[stem] = path
    missing = sorted(script_stems - set(out))
    if missing:
        raise SitePackageError(f"missing authored codec for numbered crawler(s): {missing}")
    return out


def _normalize_crawler_supersedes(script_sources: list[Path], mapping: dict[str, int]) -> dict[str, int]:
    if not mapping:
        return {}
    stems = {source.stem for source in script_sources}
    out: dict[str, int] = {}
    unknown: list[str] = []
    for raw_key, raw_value in mapping.items():
        stem = _artifact_stem(str(raw_key or "").strip())
        if stem not in stems:
            unknown.append(str(raw_key))
            continue
        if isinstance(raw_value, bool):
            raise SitePackageError("crawler supersedes values must be positive script ids")
        try:
            script_id = int(raw_value)
        except (TypeError, ValueError) as exc:
            raise SitePackageError("crawler supersedes values must be positive script ids") from exc
        if script_id <= 0:
            raise SitePackageError("crawler supersedes values must be positive script ids")
        previous = out.get(stem)
        if previous is not None and previous != script_id:
            raise SitePackageError(f"conflicting supersedes declarations for crawler {stem}")
        out[stem] = script_id
    if unknown:
        raise SitePackageError(f"crawler supersedes references unknown authored crawler(s): {sorted(unknown)}")
    return out


def _numbered_script_paths(package_dir: Path) -> list[Path]:
    return sorted(p for p in package_dir.glob("*.py") if p.stem.isdigit())


def _numbered_codec_paths(package_dir: Path) -> list[Path]:
    return sorted(p for p in package_dir.glob("*.codec.html") if p.name[:-len(".codec.html")].isdigit())


def _assert_numbered_bijection(package_dir: Path) -> None:
    scripts = {p.stem for p in _numbered_script_paths(package_dir)}
    codecs = {p.name[:-len(".codec.html")] for p in _numbered_codec_paths(package_dir)}
    missing_codecs = sorted(scripts - codecs)
    orphan_codecs = sorted(codecs - scripts)
    if missing_codecs or orphan_codecs:
        raise SitePackageError(
            "numbered crawler scripts and codecs must be one-to-one"
            f" (missing_codecs={missing_codecs}, orphan_codecs={orphan_codecs})"
        )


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
    source = SiteAiPackageManifest.model_validate(_read_json(source_path))
    target_path = target_dir / "manifest.json"
    if not target_path.is_file():
        return source
    target = SiteAiPackageManifest.model_validate(_read_json(target_path))
    rows: dict[int, CrawlerArtifactManifest] = {}
    for row in target.crawlers:
        rows[row.script_id] = row.model_copy(update={"active": False})
    for row in source.crawlers:
        rows[row.script_id] = row.model_copy(update={"active": True})
    source.crawlers = sorted(rows.values(), key=lambda item: item.script_id)
    return source


def _infer_crawler_supersedes(
    package_dir: Path,
    apex_domain_id: int,
    crawlers: list[CrawlerArtifactManifest],
) -> None:
    """Fill manifest lineage for the common one-crawler repair path.

    A multi-crawler candidate needs route-level evidence to know which old crawler
    each new crawler replaces; do not guess. For a single staged crawler replacing
    a single active production crawler, the lineage is unambiguous.
    """
    if len(crawlers) != 1:
        return
    if crawlers[0].supersedes is not None:
        return
    staging_root = staging_packages_root().resolve(strict=False)
    if not _path_is_under(package_dir.resolve(strict=False), staging_root):
        return
    manifest_path = site_package_dir(apex_domain_id) / "manifest.json"
    if not manifest_path.is_file():
        return
    production = SiteAiPackageManifest.model_validate(_read_json(manifest_path))
    active = [row for row in production.crawlers if row.active]
    if len(active) != 1:
        return
    old = active[0]
    if old.script_id == crawlers[0].script_id:
        return
    crawlers[0] = crawlers[0].model_copy(update={"supersedes": old.script_id})


def _governance_template_for_materialize(
    crawlers: list[CrawlerArtifactManifest],
    templates_by_stem: dict[str, Template],
) -> Template | None:
    changed = [row for row in crawlers if row.supersedes is not None]
    chosen = changed[0] if len(changed) == 1 else crawlers[0] if crawlers else None
    if chosen is None:
        return None
    return templates_by_stem.get(_artifact_stem(chosen.script))


def _artifact_stem(path: str) -> str:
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


def _validate_codec_governance(template: Template, meta: TemplateContractMeta) -> None:
    stored_fields = _codec_record_fields(template)
    derived_fields = {h.field for h in _active_derive_holes(template)}
    known_fields = {"source_url", *stored_fields}
    schema_fields = set(meta.record_schema.required_fields) | set(meta.record_schema.optional_fields)
    missing_schema = sorted(schema_fields - known_fields)
    if missing_schema:
        raise SitePackageError(f"record_schema references unknown codec fields: {missing_schema}")
    _validate_contract_references(meta, known_fields)
    _validate_record_asserts(meta, known_fields)
    _validate_derives(template, meta, derived_fields)
    _validate_volatiles(template, meta)
    _validate_defaults(template, meta)
    _validate_embedded_align(template)
    _validate_root_anchors(template)
    _validate_scopes(template)
    _validate_optionals(template)
    _validate_iterators(template)


def _validate_contract_references(meta: TemplateContractMeta, known_fields: set[str]) -> None:
    identity_fields = {
        meta.record_identity.source_url_field,
        meta.record_identity.render_key,
    }
    missing_identity = sorted(field for field in identity_fields if field not in known_fields)
    if missing_identity:
        raise SitePackageError(f"record_identity references unknown codec fields: {missing_identity}")


def _codec_record_fields(template: Template) -> set[str]:
    fields: set[str] = set()
    for field, _required in _record_field_items(template):
        fields.add(field)
    return fields


def _record_field_items(template: Template) -> list[tuple[str, bool]]:
    """Top-level record fields emitted by assert_extract for this template.

    Scope holes are transparent only in the deep/extracting tier. Iterators and
    optionals own one top-level field; their child holes live inside that value
    rather than in the parent record schema.
    """
    out: list[tuple[str, bool]] = []
    for hole in template.holes():
        if hole.kind == "scope":
            if hole.body is not None and hole.extract and hole.assert_depth == "deep":
                out.extend(_record_field_items(hole.body))
            continue
        fields = _stored_record_fields_for_hole(hole)
        if not fields:
            continue
        required = hole.kind == "var" and hole.presence >= 1.0
        out.extend((field, required) for field in fields)
    return out


def _stored_record_fields_for_hole(hole: object) -> list[str]:
    if hole.kind == "scope" or not hole.stored or hole.opaque or hole.volatile:
        return []
    if hole.embedded and isinstance(hole.embedded_align, dict):
        return sorted(_embedded_record_fields(hole))
    return [hole.field]


def _embedded_record_fields(hole: object) -> set[str]:
    align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
    fields: set[str] = set()
    path_fields = align.get("path_fields") if isinstance(align.get("path_fields"), dict) else {}
    string_parts = align.get("string_parts") if isinstance(align.get("string_parts"), dict) else {}
    for path in align.get("data_paths", ()) or ():
        text = str(path)
        spec = string_parts.get(text)
        if isinstance(spec, dict):
            fields.update(_json_string_part_fields(spec))
            continue
        fields.add(str(path_fields.get(text) or f"{hole.field}.{text}"))
    return fields


def _json_string_part_fields(spec: dict) -> set[str]:
    fields: set[str] = set()
    chunks = spec.get("chunks")
    if not isinstance(chunks, list):
        return fields
    for chunk in chunks:
        if isinstance(chunk, dict) and chunk.get("field"):
            fields.add(str(chunk["field"]))
    return fields


def _validate_record_asserts(meta: TemplateContractMeta, known_fields: set[str]) -> None:
    for spec in meta.record_asserts:
        missing = [field for field in spec.fields if field not in known_fields]
        if missing:
            raise SitePackageError(f"record_asserts reference unknown fields: {missing}")


def _validate_derives(template: Template, meta: TemplateContractMeta, derived_fields: set[str]) -> None:
    for target, rule in meta.derives.items():
        if target not in derived_fields:
            raise SitePackageError(f"derive target is not a derived codec hole: {target}")
        try:
            validate_derive_spec(rule.fn)
        except ValueError as exc:
            raise SitePackageError(f"invalid derive for {target}: {exc}") from exc
    _validate_derive_scope(template, meta)


def _validate_derive_scope(template: Template, meta: TemplateContractMeta) -> None:
    stored_fields = _codec_record_fields(template)
    for hole in template.holes():
        if hole.derive is not None:
            rule = meta.derives.get(hole.field)
            if rule is None:
                raise SitePackageError(f"derive target lacks meta rule: {hole.field}")
            try:
                validate_derive_spec(hole.derive)
            except ValueError as exc:
                raise SitePackageError(f"invalid derive for {hole.field}: {exc}") from exc
            refs = _derive_field_refs(hole.derive)
            missing = sorted(refs - stored_fields)
            if missing:
                raise SitePackageError(f"derive for {hole.field} references fields that are not stored codec fields: {missing}")
        child = hole.item or hole.body
        if child is not None and _derives_are_active_inside(hole):
            _validate_derive_scope(child, meta)


def _derive_field_refs(spec) -> set[str]:
    refs: set[str] = set()
    if isinstance(spec, list):
        for item in spec[1:]:
            refs.update(_derive_field_refs(item))
    elif isinstance(spec, dict) and "field" in spec:
        refs.add(str(spec["field"]))
    return refs


def _active_derive_holes(template: Template):
    for hole in _active_holes(template):
        if hole.derive is not None:
            yield hole


def _derives_are_active_inside(hole: object) -> bool:
    return hole.kind != "scope" or hole.assert_depth == "deep"


def _active_holes(template: Template):
    for hole in template.holes():
        yield hole
        child = hole.item or hole.body
        if child is not None and _derives_are_active_inside(hole):
            yield from _active_holes(child)


def _validate_volatiles(template: Template, meta: TemplateContractMeta) -> None:
    volatile_fields = {h.field for h in _active_holes(template) if h.volatile}
    volatile_fields.update(_json_volatile_fields(template))
    missing = sorted(set(meta.volatiles) - volatile_fields)
    if missing:
        raise SitePackageError(f"volatiles reference fields that are not volatile holes: {missing}")


def _json_volatile_fields(template: Template) -> set[str]:
    return _json_volatile_fields_from_holes(_active_holes(template))


def _json_volatile_fields_all(template: Template) -> set[str]:
    return _json_volatile_fields_from_holes(template.walk_holes())


def _json_volatile_fields_from_holes(holes) -> set[str]:
    fields: set[str] = set()
    for hole in holes:
        align = hole.embedded_align if isinstance(hole.embedded_align, dict) else {}
        volatile_paths = align.get("volatile_paths") if isinstance(align.get("volatile_paths"), dict) else {}
        fields.update(str(field) for field in volatile_paths.values() if str(field))
    return fields


def _validate_defaults(template: Template, meta: TemplateContractMeta) -> None:
    default_fields = {h.field for h in template.walk_holes() if h.default}
    missing = sorted(set(meta.defaults) - default_fields)
    if missing:
        raise SitePackageError(f"defaults reference fields that are not default holes: {missing}")


def _validate_embedded_align(template: Template) -> None:
    for hole in _active_holes(template):
        align = hole.embedded_align
        if hole.embedded and not isinstance(align, dict):
            raise SitePackageError(f"embedded JSON carrier lacks structural align plan: {hole.field}")
        if not align:
            continue
        if not isinstance(align, dict):
            raise SitePackageError(f"embedded_align for {hole.field} must be an object")
        data_paths = _align_string_list(align, "data_paths", hole.field)
        decode = set(_align_string_list(align, "decode", hole.field))
        constants = _align_string_map(align, "constant", hole.field, values="any")
        path_fields = _align_string_map(align, "path_fields", hole.field)
        string_parts = _align_string_map(align, "string_parts", hole.field, values="object")
        _align_string_map(align, "volatile_paths", hole.field)
        data_path_set = set(data_paths)
        unused_path_fields = sorted(set(path_fields) - data_path_set)
        if unused_path_fields:
            raise SitePackageError(f"embedded_align path_fields reference unprojected data_paths for {hole.field}: {unused_path_fields}")
        unused_string_parts = sorted(set(string_parts) - data_path_set)
        if unused_string_parts:
            raise SitePackageError(f"embedded_align string_parts reference unprojected data_paths for {hole.field}: {unused_string_parts}")
        for path, spec in string_parts.items():
            _validate_string_part_spec(hole.field, path, spec)
        for path in decode:
            if "~" in path:
                raise SitePackageError(f"embedded_align decode chain exceeds supported depth for {hole.field}: {path}")
        for path in _embedded_aligned_paths_from_validated(
            data_paths=data_paths,
            constants=constants,
            path_fields=path_fields,
            string_parts=string_parts,
            volatile_paths=_align_string_map(align, "volatile_paths", hole.field),
        ):
            if path.count("~") > 1:
                raise SitePackageError(f"embedded_align decode chain exceeds supported depth for {hole.field}: {path}")
            if "~" in path:
                base, inner = path.split("~", 1)
                if not base or not inner or base not in decode:
                    raise SitePackageError(f"embedded_align decoded path lacks matching decode base for {hole.field}: {path}")


def _align_string_list(align: dict, key: str, field: str) -> list[str]:
    value = align.get(key, [])
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise SitePackageError(f"embedded_align {key} for {field} must be a list of strings")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise SitePackageError(f"embedded_align {key} for {field} must be a list of non-empty strings")
        out.append(item)
    return out


def _align_string_map(align: dict, key: str, field: str, *, values: str = "string") -> dict[str, object]:
    value = align.get(key, {})
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SitePackageError(f"embedded_align {key} for {field} must be an object")
    out: dict[str, object] = {}
    for raw_key, raw_value in value.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise SitePackageError(f"embedded_align {key} for {field} must have non-empty string keys")
        if values == "string" and (not isinstance(raw_value, str) or not raw_value.strip()):
            raise SitePackageError(f"embedded_align {key} for {field} must map to non-empty strings")
        if values == "object" and not isinstance(raw_value, dict):
            raise SitePackageError(f"embedded_align {key} for {field} must map to objects")
        out[raw_key] = raw_value
    return out


def _validate_string_part_spec(field: str, path: str, spec: object) -> None:
    chunks = spec.get("chunks") if isinstance(spec, dict) else None
    if not isinstance(chunks, list) or not chunks:
        raise SitePackageError(f"embedded_align string_parts for {field}.{path} must contain chunks")
    has_field = False
    for chunk in chunks:
        if not isinstance(chunk, dict):
            raise SitePackageError(f"embedded_align string_parts for {field}.{path} chunks must be objects")
        keys = set(chunk)
        if keys == {"lit"}:
            if not isinstance(chunk["lit"], str):
                raise SitePackageError(f"embedded_align string_parts for {field}.{path} lit chunks must be strings")
            continue
        if keys == {"field"}:
            if not isinstance(chunk["field"], str) or not chunk["field"].strip():
                raise SitePackageError(f"embedded_align string_parts for {field}.{path} field chunks must name a field")
            has_field = True
            continue
        raise SitePackageError(f"embedded_align string_parts for {field}.{path} chunks must contain exactly lit or field")
    if not has_field:
        raise SitePackageError(f"embedded_align string_parts for {field}.{path} must extract at least one field")


def _embedded_aligned_paths_from_validated(
    *,
    data_paths: list[str],
    constants: dict[str, object],
    path_fields: dict[str, object],
    string_parts: dict[str, object],
    volatile_paths: dict[str, object],
) -> list[str]:
    paths: list[str] = []
    paths.extend(data_paths)
    paths.extend(constants)
    paths.extend(path_fields)
    paths.extend(string_parts)
    paths.extend(volatile_paths)
    return paths


def _validate_iterators(template: Template) -> None:
    for hole in template.walk_holes():
        if hole.kind != "iter":
            continue
        if hole.item is not None and not _leading_literal_anchor(hole.item):
            raise SitePackageError(f"iterator_unanchored: {hole.field}")
        minimum = hole.min_count if hole.min_count is not None else (hole.count[0] if hole.count else 1)
        maximum = hole.max_count
        if minimum < 0:
            raise SitePackageError(f"invalid iterator min_count for {hole.field}: {minimum}")
        if maximum is not None and maximum < 0:
            raise SitePackageError(f"invalid iterator max_count for {hole.field}: {maximum}")
        if maximum is not None and maximum < minimum:
            raise SitePackageError(f"iterator max_count must be >= min_count for {hole.field}")


def _validate_optionals(template: Template) -> None:
    for hole in template.walk_holes():
        if hole.kind == "opt" and hole.body is not None and not _leading_literal_anchor(hole.body):
            raise SitePackageError(f"optional_unanchored: {hole.field}")


def _validate_scopes(template: Template) -> None:
    for hole in template.walk_holes():
        if hole.kind != "scope":
            continue
        if hole.assert_depth not in ASSERT_DEPTH_VALUES:
            raise SitePackageError(f"invalid scope assert_depth for {hole.field}: {hole.assert_depth}")
        if not isinstance(hole.extract, bool):
            raise SitePackageError(f"invalid scope extract flag for {hole.field}: {hole.extract}")
        if hole.body is not None and not _leading_literal_anchor(hole.body):
            raise SitePackageError(f"scope_unanchored: {hole.field}")


def _validate_root_anchors(template: Template) -> None:
    if _first_literal_anchor(template) is None:
        raise SitePackageError("codec template must contain at least one literal anchor")


def _first_literal_anchor(template: Template) -> str | None:
    for part in template.parts:
        if isinstance(part, str):
            lit = canon_literal(part)
            if lit:
                return lit
    return None


def _leading_literal_anchor(template: Template) -> str | None:
    if not template.parts or not isinstance(template.parts[0], str):
        return None
    return canon_literal(template.parts[0]) or None


def derive_codec_meta(template: Template, *, apex_hostname: str | None = None) -> dict:
    """Derive a self-describing, codec-extraction-ready contract meta from a codec's holes (D1).

    The record is hole-keyed; ``source_url`` is injected by the capture path. Required =
    always-present stored atomic holes + source_url; key = source_url; useful_data = every
    stored hole. This makes any induced/authored codec directly usable as the production
    extractor without a hand-authored schema (the "template IS the schema" unification).

    Authored ``semantic_policy`` (noise classification) and ``failure_policy`` are preserved;
    ``page_required_selectors`` is dropped (codec literal anchors are the structural assert, §8).
    """
    required = ["source_url"]
    optional: list[str] = []
    for field, is_required in _record_field_items(template):
        if is_required:
            required.append(field)
        else:
            optional.append(field)
    useful = sorted(_codec_record_fields(template)) or ["source_url"]
    authored = template.meta or {}
    meta: dict = {
        "contract_version": "site-ai-template-v1",
        "apex_hostname": apex_hostname,
        "record_schema": {
            "record_type": template.page_type or "record",
            "required_fields": list(dict.fromkeys(required)),
            "optional_fields": list(dict.fromkeys(optional)),
            "key_fields": ["source_url"],
        },
        "record_identity": {"source_url_field": "source_url", "url_to_record_cardinality": "one"},
        "semantic_policy": {"useful_data": list(dict.fromkeys(useful))},
        "extraction_engine": "codec",
    }
    if isinstance(authored.get("record_identity"), dict):
        meta["record_identity"] = authored["record_identity"]
    if _complete_record_schema(authored.get("record_schema")):
        meta["record_schema"] = authored["record_schema"]
    if isinstance(authored.get("semantic_policy"), dict) and authored["semantic_policy"].get("useful_data"):
        meta["semantic_policy"] = authored["semantic_policy"]
    if isinstance(authored.get("record_asserts"), list):
        meta["record_asserts"] = authored["record_asserts"]
    if isinstance(authored.get("runtime_asserts"), dict):
        meta["runtime_asserts"] = authored["runtime_asserts"]
    elif isinstance(authored.get("record_asserts"), dict):
        # Legacy authored templates used record_asserts for platform record/render gates.
        # Normalize once so record_asserts can mean codec cross-field relations.
        meta["runtime_asserts"] = authored["record_asserts"]
    if isinstance(authored.get("failure_policy"), dict):
        meta["failure_policy"] = authored["failure_policy"]
    derives = _derive_meta(template, authored.get("derives") if isinstance(authored.get("derives"), dict) else {})
    if derives:
        meta["derives"] = derives
    volatiles = _volatile_meta(template, authored.get("volatiles") if isinstance(authored.get("volatiles"), dict) else {})
    if volatiles:
        meta["volatiles"] = volatiles
    if isinstance(authored.get("defaults"), dict):
        meta["defaults"] = authored["defaults"]
    if "schema_migration" in authored:
        meta["schema_migration"] = authored["schema_migration"]
    if isinstance(authored.get("change_plan"), dict):
        meta["change_plan"] = authored["change_plan"]
    if isinstance(authored.get("owned_attr_prefixes"), list):
        meta["owned_attr_prefixes"] = authored["owned_attr_prefixes"]
    return meta


def _complete_record_schema(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    if not all(key in value for key in ("record_type", "required_fields", "key_fields")):
        return False
    return True


def _schema_fields(schema: dict) -> list[str]:
    out: list[str] = []
    for key in ("required_fields", "optional_fields", "key_fields"):
        values = schema.get(key)
        if isinstance(values, list):
            out.extend(str(item).strip() for item in values if str(item).strip())
    return out


def _derive_meta(template: Template, authored: dict) -> dict[str, dict[str, object]]:
    active = list(_active_derive_holes(template))
    inactive_only = {h.field for h in template.walk_holes() if h.derive is not None} - {h.field for h in active}
    out = {str(k): dict(v) for k, v in authored.items() if isinstance(v, dict) and str(k) not in inactive_only}
    for hole in active:
        spec = dict(out.get(hole.field) or {})
        spec["fn"] = hole.derive
        spec.setdefault("match", "exact")
        spec.setdefault("on_fail", "hard_fail")
        out[hole.field] = spec
    return out


def _volatile_meta(template: Template, authored: dict) -> dict[str, dict[str, object]]:
    active_fields = {h.field for h in _active_holes(template) if h.volatile}
    active_fields.update(_json_volatile_fields(template))
    all_fields = {h.field for h in template.walk_holes() if h.volatile}
    all_fields.update(_json_volatile_fields_all(template))
    inactive_only = all_fields - active_fields
    out = {str(k): dict(v) for k, v in authored.items() if isinstance(v, dict) and str(k) not in inactive_only}
    for hole in _active_holes(template):
        if hole.volatile:
            out.setdefault(hole.field, {"type": "string"})
    for field in _json_volatile_fields(template):
        out.setdefault(field, {"type": "string"})
    return out

def _ensure_package_dirs(package_dir: Path) -> None:
    for relative in (
        Path("scripts"),
        Path("prompts"),
        Path("notes"),
        Path("reviews"),
    ):
        (package_dir / relative).mkdir(parents=True, exist_ok=True)


def _remove_retired_shared_artifacts(package_dir: Path) -> None:
    for relative in RETIRED_SHARED_ARTIFACTS:
        path = package_dir / relative
        if path.is_file():
            path.unlink()
    for relative in (Path("contracts"), Path("templates")):
        path = package_dir / relative
        try:
            path.rmdir()
        except OSError:
            pass


def _ensure_global_assets(root: Path) -> None:
    for key, relative in GLOBAL_ASSETS.items():
        label = key.replace("_", " ").title()
        _ensure_text(root / relative, f"# {label}\n")


def _script_for_path(db: Session, script_path: str) -> CrawlerScript:
    row = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
    if row is not None:
        return row
    row = CrawlerScript(script_path=script_path, status=ScriptStatus.TRIAL, is_active=False)
    db.add(row)
    db.flush()
    return row


def _rewrite_script_paths_under(db: Session, *, source_dir: Path, target_dir: Path) -> None:
    rows = db.query(CrawlerScript).all()
    for row in rows:
        old_path = Path(row.script_path).expanduser().resolve(strict=False)
        if not _path_is_under(old_path, source_dir):
            continue
        relative = old_path.relative_to(source_dir)
        row.script_path = str(target_dir / relative)


def _path_is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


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


def _ensure_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(content, encoding="utf-8")


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")




def _migrations_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "def migration_plan() -> dict[str, object]:\n"
        "    return {\n"
        "        'profile': 'site-ai-migration-plan-v1',\n"
        "        'production_data_action': 'none',\n"
        "        'recrawl_needed': False,\n"
        "        'custom_tables': [],\n"
        "    }\n"
    )


def _autonomous_daemon_source() -> str:
    return (
        "from __future__ import annotations\n\n"
        "def autonomous_plan() -> dict[str, object]:\n"
        "    return {\n"
        "        'profile': 'site-ai-autonomous-daemon-plan-v1',\n"
        "        'enabled': True,\n"
        "        'requires_review_before_start': True,\n"
        "        'owns_queue': True,\n"
        "    }\n\n"
        "def run_once() -> dict[str, object]:\n"
        "    return {'status': 'idle', 'reason': 'no_autonomous_queue_item'}\n"
    )
