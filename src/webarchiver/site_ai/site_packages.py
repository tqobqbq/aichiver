from __future__ import annotations

import json
import re
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.script_runtime.loader import get_script_root
from webarchiver.site_ai.contracts import SiteAiPackageManifest, TemplateContract, TemplateContractMeta
from webarchiver.site_ai.governance import create_staging_package
from webarchiver.site_ai.path_safety import PathSafetyError, assert_no_symlinks, resolve_under
from webarchiver.site_ai.review_assets import GLOBAL_ASSETS
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.model import Template


SITE_PACKAGES_DIRNAME = "site_packages"
SITE_AI_STAGING_DIRNAME = ".site_ai_staging"
TEMPLATE_PATH = Path("contracts") / "template.json"
CODEC_PATH = Path("contracts") / "codec.html"
QUALITY_CASES_PATH = "quality_cases.jsonl"

_SAFE_APEX_RE = re.compile(r"[^a-z0-9.-]+")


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
    router_path: str,
    template_path: str,
    apex_hostname: str,
    apex_domain_id: int | None = None,
    root: Path | None = None,
) -> dict[str, object]:
    """Copy the agent-authored numbered ``.py`` scripts + ``router.py`` + ``template.json`` into a
    (staging) site package. The template carries the dissolved extraction contract; nothing is
    compiled from a typed spec."""
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise LookupError(f"script not found: {script_id}")
    if apex_domain_id is None:
        raise SitePackageError("apex_domain_id is required for site package materialization")
    if not scripts:
        raise SitePackageError("at least one authored script is required")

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

    template = Template.from_dict(_read_json(Path(template_path)))
    template.meta = derive_codec_meta(template, apex_hostname=apex_hostname)  # D1: the codec IS the schema
    TemplateContractMeta.model_validate(template.meta)  # fail fast on a malformed dissolved contract

    route_scripts: list[dict[str, object]] = []
    for index, source in enumerate(scripts):
        source_path = Path(source).expanduser().resolve(strict=False)
        if not source_path.is_file():
            raise FileNotFoundError(f"authored script not found: {source}")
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
        route_scripts.append({"script_id": row.id, "script_path": str(dest), "package_relative_path": source_path.name})
    primary_script_id = int(route_scripts[0]["script_id"])

    _write_text(package_dir / "router.py", Path(router_path).read_text(encoding="utf-8"))
    _write_json(package_dir / TEMPLATE_PATH, template.to_dict())
    _write_text(package_dir / CODEC_PATH, to_codec_html(template))   # §1: the single annotated-HTML artifact

    manifest = SiteAiPackageManifest(
        apex_hostname=apex_hostname,
        apex_domain_id=apex_domain_id,
        script_id=primary_script_id,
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
        change_plan = template.meta.get("change_plan")
        site_package, trial_run = create_staging_package(
            db,
            apex_domain_id=apex_domain_id,
            apex_hostname=safe_apex_folder(apex_hostname),
            script_id=primary_script_id,
            package_dir=package_dir,
            manifest=manifest,
            template_meta=template.meta,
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
        "template_path": str(package_dir / TEMPLATE_PATH),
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
    # Merge into production: overwrite shared files (router.py / manifest.json / template.json /
    # contracts/*), ADD the new numbered N.py, and NEVER delete an existing production script.
    # Numbered scripts are immutable and append-only — a changed crawler is a new N.py + a new
    # router.py that re-points at it (the prior versions stay on disk).
    target_dir.mkdir(parents=True, exist_ok=True)
    for src in sorted(p for p in source_dir.rglob("*") if p.is_file()):
        relative = src.relative_to(source_dir)
        try:
            dest = resolve_under(target_dir, str(relative), label="promoted package file")
        except PathSafetyError as exc:
            raise SitePackageError(str(exc)) from exc
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(src.read_bytes())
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


def migrate_package_to_codec(package_dir: Path) -> dict:
    """Migrate an existing package to codec extraction (D1): re-derive the contract from the
    package's own codec/template holes and rewrite both artifacts with extraction_engine=codec.
    Idempotent. Deterministic — field names come from the holes (re-author later for nicer names)."""
    template = _read_codec_template(package_dir)   # fresh (uncached) copy: we mutate it below
    template.meta = derive_codec_meta(template, apex_hostname=template.meta.get("apex_hostname"))
    _write_text(package_dir / CODEC_PATH, to_codec_html(template))
    _write_json(package_dir / TEMPLATE_PATH, template.to_dict())
    return {
        "package_dir": str(package_dir),
        "extraction_engine": "codec",
        "record_type": template.meta["record_schema"]["record_type"],
        "required_fields": template.meta["record_schema"]["required_fields"],
    }


def load_package_manifest(package_dir: Path) -> SiteAiPackageManifest:
    return SiteAiPackageManifest.model_validate(_read_json(package_dir / "manifest.json"))


def load_template_contract(package_dir: Path) -> TemplateContract:
    return TemplateContract.from_template(Template.from_dict(_read_json(package_dir / TEMPLATE_PATH)))


def _read_codec_template(package_dir: Path) -> Template:
    codec = package_dir / CODEC_PATH
    if codec.is_file():
        return from_codec_html(codec.read_text(encoding="utf-8"))
    return Template.from_dict(_read_json(package_dir / TEMPLATE_PATH))


@lru_cache(maxsize=256)
def _load_codec_cached(package: str, _key: tuple) -> Template:
    return _read_codec_template(Path(package))


def load_codec(package_dir: Path) -> Template:
    """Load the codec artifact as a Template (the §1 single source of truth), parsed once per
    package version (R8 §5.3: every captured page now extracts via the codec — no per-page
    re-parse). Prefers contracts/codec.html, falls back to template.json during migration (§9.1).

    The returned Template is SHARED (cache-keyed by the source file's path+mtime+size) and must be
    treated read-only — extract/assert/render never mutate it; ``migrate_package_to_codec`` reads
    a fresh copy.
    """
    codec = package_dir / CODEC_PATH
    src = codec if codec.is_file() else (package_dir / TEMPLATE_PATH)
    st = src.stat() if src.exists() else None
    key = (str(src), st.st_mtime_ns, st.st_size) if st else (str(src), 0, 0)
    return _load_codec_cached(str(package_dir), key)


def derive_codec_meta(template: Template, *, apex_hostname: str | None = None) -> dict:
    """Derive a self-describing, codec-extraction-ready contract meta from a codec's holes (D1).

    The record is hole-keyed; ``source_url`` is injected by the capture path. Required =
    always-present stored atomic holes + source_url; key = source_url; useful_data = every
    stored hole. This makes any induced/authored codec directly usable as the production
    extractor without a hand-authored schema (the "template IS the schema" unification).

    Authored ``semantic_policy`` (noise classification) and ``failure_policy`` are preserved;
    ``page_required_selectors`` is dropped (codec literal anchors are the structural assert, §8).
    """
    top = list(template.holes())
    required = ["source_url"] + [h.field for h in top
                                 if h.stored and h.kind == "var" and not h.opaque and h.presence >= 1.0]
    optional = [h.field for h in top if h.field not in required and h.stored and not h.opaque]
    useful = [h.field for h in template.walk_holes() if h.stored and not h.opaque] or ["source_url"]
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
    authored = template.meta or {}
    if isinstance(authored.get("semantic_policy"), dict) and authored["semantic_policy"].get("useful_data"):
        meta["semantic_policy"] = authored["semantic_policy"]
    if isinstance(authored.get("failure_policy"), dict):
        meta["failure_policy"] = authored["failure_policy"]
    return meta

def _ensure_package_dirs(package_dir: Path) -> None:
    for relative in (
        Path("contracts"),
        Path("scripts"),
        Path("templates"),
        Path("prompts"),
        Path("notes"),
        Path("reviews"),
    ):
        (package_dir / relative).mkdir(parents=True, exist_ok=True)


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

