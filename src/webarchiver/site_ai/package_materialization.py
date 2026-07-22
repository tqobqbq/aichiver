from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from webarchiver.application.crawl_plans import parse_entrypoint
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import CrawlerScript
from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.codec_loader import codec_relative_for_script
from webarchiver.site_ai.contracts import (
    CrawlerArtifactManifest,
    LiveCheck,
    PlanRegistration,
    SiteAiPackageManifest,
)
from webarchiver.site_ai.errors import SitePackageError
from webarchiver.site_ai.trial_governance import create_staging_package
from webarchiver.site_ai.package_crawlers import (
    assert_numbered_bijection,
    authored_codec_sources,
    normalize_crawler_supersedes,
    samples_for_codec,
    validate_codec_round_trip_samples,
)
from webarchiver.site_ai.package_io import (
    QUALITY_CASES_PATH,
    ensure_global_assets,
    ensure_package_dirs,
    ensure_text,
    migrations_source,
    path_is_under,
    write_json,
    write_text,
)
from webarchiver.site_ai.package_lineage import artifact_stem, load_package_manifest
from webarchiver.site_ai.package_paths import (
    nonnegative_script_id,
    safe_apex_folder,
    site_package_dir,
    site_packages_root,
    staging_packages_root,
)
from webarchiver.site_ai.path_safety import PathSafetyError, assert_no_symlinks, resolve_under
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html


def materialize_site_package(
    db: Session,
    *,
    script_id: int,
    target_script_id: int | None = None,
    scripts: list[str],
    codecs: list[str],
    router_path: str,
    apex_hostname: str,
    apex_domain_id: int | None = None,
    root: Path | None = None,
    round_trip_samples_by_codec: dict[str, list[dict | str]] | None = None,
    crawler_supersedes: dict[str, int] | None = None,
    plans_module_path: str | None = None,
    plans: dict[str, int | None | dict[str, object]] | None = None,
    live_checks: list[LiveCheck | dict[str, object]] | None = None,
) -> dict[str, object]:
    """Copy authored crawlers, codecs, router — and optionally plans.py with
    its manifest.plans registrations — into a staging site package."""
    script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
    if script is None:
        raise LookupError(f"script not found: {script_id}")
    if apex_domain_id is None:
        raise SitePackageError("apex_domain_id is required for site package materialization")
    if not scripts:
        raise SitePackageError("at least one authored script is required")
    if not codecs:
        raise SitePackageError("at least one authored codec is required")
    if plans and not plans_module_path:
        raise SitePackageError("plans registrations require an authored plans.py")

    resolved_target_script_id = nonnegative_script_id(
        script_id if target_script_id is None else target_script_id
    )
    package_dir = _materialization_dir(resolved_target_script_id, root=root)
    ensure_package_dirs(package_dir)
    script_sources = _script_sources(scripts)
    codec_sources = authored_codec_sources(script_sources, codecs)
    explicit_supersedes = normalize_crawler_supersedes(script_sources, crawler_supersedes or {})
    if isinstance(db, Session) and len(explicit_supersedes) > 1:
        raise SitePackageError("package governance accepts one superseded crawler per materialization")

    route_scripts: list[dict[str, object]] = []
    crawler_manifest: list[CrawlerArtifactManifest] = []
    templates_by_stem: dict[str, Template] = {}
    for index, source_path in enumerate(script_sources):
        row, codec_template = _materialize_crawler(
            db,
            package_dir=package_dir,
            primary_script=script,
            source_path=source_path,
            codec_source=codec_sources[source_path.stem],
            apex_hostname=apex_hostname,
            round_trip_samples_by_codec=round_trip_samples_by_codec,
            target_script_id=resolved_target_script_id,
            is_primary=index == 0,
        )
        codec_rel = codec_relative_for_script(source_path.name)
        route_scripts.append(
            {
                "script_id": row.id,
                "script_path": str(package_dir / source_path.name),
                "package_relative_path": source_path.name,
                "codec_relative_path": str(codec_rel),
            }
        )
        crawler_manifest.append(
            CrawlerArtifactManifest(
                script_id=int(row.id),
                script=source_path.name,
                codec=str(codec_rel),
                supersedes=explicit_supersedes.get(source_path.stem),
            )
        )
        templates_by_stem[source_path.stem] = codec_template

    _infer_crawler_supersedes(package_dir, resolved_target_script_id, crawler_manifest)
    new_crawler_script_id = int(route_scripts[0]["script_id"])
    write_text(package_dir / "router.py", Path(router_path).read_text(encoding="utf-8"))
    plan_registrations = _materialize_plans(
        db,
        package_dir=package_dir,
        target_script_id=resolved_target_script_id,
        plans_module_path=plans_module_path,
        plans=plans or {},
    )
    assert_numbered_bijection(package_dir)
    governance_template = _governance_template_for_materialize(crawler_manifest, templates_by_stem)
    if governance_template is None:
        raise SitePackageError("at least one authored crawler is required")

    manifest = SiteAiPackageManifest(
        apex_hostname=apex_hostname,
        apex_domain_id=apex_domain_id,
        script_id=resolved_target_script_id,
        crawlers=crawler_manifest,
        plans=plan_registrations,
        live_checks=list(live_checks or []),
        status="staging",
        entrypoints={"router": "router.py"},
    )
    write_json(package_dir / "manifest.json", manifest.model_dump(mode="json", exclude_none=True))
    _ensure_package_assets(package_dir)
    ensure_global_assets(root or site_packages_root())

    site_package = trial_run = None
    if isinstance(db, Session):
        change_plan = governance_template.meta.get("change_plan")
        site_package, trial_run = create_staging_package(
            db,
            apex_domain_id=apex_domain_id,
            apex_hostname=safe_apex_folder(apex_hostname),
            script_id=resolved_target_script_id,
            package_dir=package_dir,
            manifest=manifest,
            template_meta=governance_template.meta,
            change_plan=change_plan if isinstance(change_plan, dict) else {},
        )
        db.flush()
    return {
        "script_id": new_crawler_script_id,
        "target_script_id": resolved_target_script_id,
        "site_package_id": site_package.id if site_package is not None else None,
        "trial_run_id": trial_run.id if trial_run is not None else None,
        "package_kind": "site_ai_apex_package",
        "apex_hostname": safe_apex_folder(apex_hostname),
        "folder_path": str(package_dir),
        "script_path": str(route_scripts[0]["script_path"]),
        "route_scripts": route_scripts,
        "router_path": str(package_dir / "router.py"),
        "codec_path": str(package_dir / route_scripts[0]["codec_relative_path"]),
        "codec_paths": [str(package_dir / item["codec_relative_path"]) for item in route_scripts],
        "manifest_path": str(package_dir / "manifest.json"),
        "live_checks": [
            check.model_dump(mode="json") for check in manifest.live_checks
        ],
    }


def _materialization_dir(script_id: int, *, root: Path | None) -> Path:
    if root is not None:
        try:
            assert_no_symlinks(root, label="site package root")
            package_dir = resolve_under(root, str(nonnegative_script_id(script_id)), label="site package dir")
        except PathSafetyError as exc:
            raise SitePackageError(str(exc)) from exc
    else:
        package_dir = site_package_dir(script_id).resolve(strict=False)
    try:
        assert_no_symlinks(package_dir, label="site package")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    return package_dir


def _script_sources(scripts: list[str]) -> list[Path]:
    sources: list[Path] = []
    for source in scripts:
        source_path = Path(source).expanduser().resolve(strict=False)
        if not source_path.is_file():
            raise FileNotFoundError(f"authored script not found: {source}")
        sources.append(source_path)
    return sources


def _materialize_crawler(
    db: Session,
    *,
    package_dir: Path,
    primary_script: CrawlerScript,
    source_path: Path,
    codec_source: Path,
    apex_hostname: str,
    round_trip_samples_by_codec: dict[str, list[dict | str]] | None,
    target_script_id: int,
    is_primary: bool,
) -> tuple[CrawlerScript, Template]:
    try:
        dest = resolve_under(package_dir, source_path.name, label="package script")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    _assert_append_only_name(
        target_script_id=target_script_id,
        relative_path=Path(source_path.name),
        staged_path=dest,
    )
    write_text(dest, source_path.read_text(encoding="utf-8"))
    row = primary_script if is_primary else _script_for_path(db, str(dest))
    if is_primary:
        primary_script.script_path = str(dest)
        db.flush()

    codec_rel = codec_relative_for_script(source_path.name)
    codec_template = prepare_codec_template(
        from_codec_html(codec_source.read_text(encoding="utf-8")),
        apex_hostname=apex_hostname,
    )
    codec_html = to_codec_html(codec_template)
    if to_codec_html(from_codec_html(codec_html)) != codec_html:
        raise SitePackageError("materialized codec text failed canonical fixed-point")
    codec_plan = compile_codec_html(codec_html)
    samples = samples_for_codec(codec_rel, round_trip_samples_by_codec)
    if not samples:
        raise SitePackageError(f"missing round-trip samples for {codec_rel}")
    validate_codec_round_trip_samples(codec_plan, samples, label=str(codec_rel))
    codec_dest = package_dir / codec_rel
    _assert_append_only_name(
        target_script_id=target_script_id,
        relative_path=codec_rel,
        staged_path=codec_dest,
    )
    write_text(codec_dest, codec_html)
    return row, codec_template


def _assert_append_only_name(
    *,
    target_script_id: int,
    relative_path: Path,
    staged_path: Path,
) -> None:
    production_path = site_package_dir(target_script_id) / relative_path
    if staged_path.exists() or production_path.exists():
        raise SitePackageError(
            f"numbered crawler artifact already exists; choose an unused number: {relative_path}"
        )


def _ensure_package_assets(package_dir: Path) -> None:
    ensure_text(package_dir / QUALITY_CASES_PATH, "")
    write_text(package_dir / "scripts" / "migrations.py", migrations_source())
    ensure_text(package_dir / "notes" / "local_notes.md", "# Local notes\n")
    ensure_text(package_dir / "notes" / "route_notes.md", "# Route notes\n")
    ensure_text(package_dir / "notes" / "known_failures.md", "# Known failures\n")
    ensure_text(package_dir / "prompts" / "local_prompt.md", "# Local prompt\n")
    ensure_text(package_dir / "reviews" / "review_history.jsonl", "")


def _infer_crawler_supersedes(
    package_dir: Path,
    target_script_id: int,
    crawlers: list[CrawlerArtifactManifest],
) -> None:
    if len(crawlers) != 1 or crawlers[0].supersedes is not None:
        return
    staging_root = staging_packages_root().resolve(strict=False)
    if not path_is_under(package_dir.resolve(strict=False), staging_root):
        return
    manifest_path = site_package_dir(target_script_id) / "manifest.json"
    if not manifest_path.is_file():
        return
    production = load_package_manifest(manifest_path.parent)
    active = [row for row in production.crawlers if row.active]
    if len(active) != 1:
        return
    old = active[0]
    if old.script_id != crawlers[0].script_id:
        crawlers[0] = crawlers[0].model_copy(update={"supersedes": old.script_id})


def _governance_template_for_materialize(
    crawlers: list[CrawlerArtifactManifest],
    templates_by_stem: dict[str, Template],
) -> Template | None:
    changed = [row for row in crawlers if row.supersedes is not None]
    chosen = changed[0] if len(changed) == 1 else crawlers[0] if crawlers else None
    return templates_by_stem.get(artifact_stem(chosen.script)) if chosen is not None else None


def _script_for_path(db: Session, script_path: str) -> CrawlerScript:
    row = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
    if row is not None:
        return row
    row = CrawlerScript(script_path=script_path, status=ScriptStatus.TRIAL, is_active=False)
    db.add(row)
    db.flush()
    return row


def _materialize_plans(
    db: Session,
    *,
    package_dir: Path,
    target_script_id: int,
    plans_module_path: str | None,
    plans: dict[str, int | None | dict[str, object]],
) -> list[PlanRegistration]:
    """Copy plans.py into the package and register it as a crawler script.

    Only builds the manifest declarations; the crawl_plans rows are upserted
    at approval time (promotion), so a staging trial never schedules anything.
    """
    if not plans_module_path:
        return []
    source = Path(plans_module_path).expanduser().resolve(strict=False)
    if not source.is_file():
        raise SitePackageError(f"authored plans module not found: {plans_module_path}")
    registrations: list[PlanRegistration] = []
    for entry, declaration in sorted(plans.items()):
        module_file, _function = parse_entrypoint(entry)
        if module_file != source.name:
            raise SitePackageError(
                f"plan entry {entry!r} does not reference the authored module {source.name}"
            )
        if isinstance(declaration, dict):
            registration = PlanRegistration(
                entry=entry,
                interval_seconds=declaration.get("interval_seconds"),
                max_run_seconds=declaration.get("max_run_seconds"),
                no_progress_seconds=declaration.get("no_progress_seconds"),
            )
        else:
            registration = PlanRegistration(entry=entry, interval_seconds=declaration)
        registrations.append(registration)
    dest = package_dir / source.name
    write_text(dest, source.read_text(encoding="utf-8"))
    if isinstance(db, Session):
        # plans.py is a stable package entrypoint, unlike numbered crawler
        # artifacts. Reusing the already-promoted row avoids a duplicate
        # unique script_path when a package is rewritten in place. A new
        # package still gets a staging row, which promotion rewrites normally.
        production_dest = site_package_dir(target_script_id).resolve(strict=False) / source.name
        existing = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.script_path == str(production_dest))
            .one_or_none()
        )
        if existing is None:
            _script_for_path(db, str(dest))
    return registrations


__all__ = ["materialize_site_package"]
