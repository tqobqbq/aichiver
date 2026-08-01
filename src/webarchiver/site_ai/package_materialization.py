from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import exists, literal, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from webarchiver.application.crawl_plans import parse_entrypoint
from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import (
    ApexDomain,
    CrawlPlan,
    CrawlerScript,
    SiteAiPackage,
)
from webarchiver.site_ai.codec_governance import prepare_codec_template
from webarchiver.site_ai.codec_loader import codec_relative_for_script
from webarchiver.site_ai.contracts import (
    ActiveCrawlAssessment,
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
    write_text,
)
from webarchiver.site_ai.package_durability import publish_directory_durably
from webarchiver.site_ai.package_lineage import artifact_stem
from webarchiver.site_ai.package_lineage_identity import (
    DeployedPackageLineage,
    lock_deployed_predecessor,
)
from webarchiver.site_ai.package_paths import (
    nonnegative_script_id,
    safe_apex_folder,
    site_package_dir,
    site_packages_root,
)
from webarchiver.site_ai.path_safety import PathSafetyError, assert_no_symlinks, resolve_under
from webarchiver.site_ai.template_tree.codec import from_codec_html, to_codec_html
from webarchiver.site_ai.template_tree.model import Template
from webarchiver.site_ai.template_tree.plan import compile_codec_html


@dataclass(frozen=True, slots=True)
class PreparedScriptReservation:
    script_id: int
    expected_draft_path: str
    expected_status: ScriptStatus
    expected_is_active: bool


@dataclass(frozen=True, slots=True)
class PreparedCrawler:
    draft_path: str
    script_name: str
    codec_relative: str


@dataclass(frozen=True, slots=True)
class PreparedSitePackage:
    staging_package_dir: Path
    final_package_dir: Path
    target_script_id: int
    apex_hostname: str
    apex_domain_id: int
    primary_reservation: PreparedScriptReservation
    crawlers: tuple[PreparedCrawler, ...]
    explicit_supersedes: tuple[tuple[str, int], ...]
    templates_by_stem: dict[str, Template]
    active_crawl: ActiveCrawlAssessment
    plan_registrations: tuple[PlanRegistration, ...]
    plans_module_name: str | None
    live_checks: tuple[LiveCheck | dict[str, object], ...]


@dataclass(frozen=True, slots=True)
class _CrawlerBinding:
    row: CrawlerScript
    script_name: str
    codec_relative: str
    final_path: str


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
    active_crawl: ActiveCrawlAssessment | dict[str, object],
    plans_module_path: str | None = None,
    plans: dict[str, int | None | dict[str, object]] | None = None,
    live_checks: list[LiveCheck | dict[str, object]] | None = None,
) -> dict[str, object]:
    """Prepare every byte before atomically publishing the DB-backed package."""

    if apex_domain_id is None:
        raise SitePackageError(
            "apex_domain_id is required for site package materialization"
        )
    final_root = Path(root) if root is not None else site_packages_root()
    staging_root = final_root / f".prepared-{uuid4().hex}"
    prepared = prepare_site_package(
        script_id=script_id,
        target_script_id=target_script_id,
        scripts=scripts,
        codecs=codecs,
        router_path=router_path,
        apex_hostname=apex_hostname,
        apex_domain_id=apex_domain_id,
        staging_root=staging_root,
        final_root=final_root,
        round_trip_samples_by_codec=round_trip_samples_by_codec,
        crawler_supersedes=crawler_supersedes,
        active_crawl=active_crawl,
        plans_module_path=plans_module_path,
        plans=plans,
        live_checks=live_checks,
    )
    return publish_prepared_site_package(db, prepared)


def prepare_site_package(
    *,
    script_id: int,
    target_script_id: int | None,
    scripts: list[str],
    codecs: list[str],
    router_path: str,
    apex_hostname: str,
    apex_domain_id: int,
    staging_root: Path,
    final_root: Path,
    round_trip_samples_by_codec: dict[str, list[dict | str]] | None = None,
    crawler_supersedes: dict[str, int] | None = None,
    active_crawl: ActiveCrawlAssessment | dict[str, object],
    plans_module_path: str | None = None,
    plans: dict[str, int | None | dict[str, object]] | None = None,
    live_checks: list[LiveCheck | dict[str, object]] | None = None,
) -> PreparedSitePackage:
    """Validate and build immutable candidate files without durable DB writes."""

    if not scripts:
        raise SitePackageError("at least one authored script is required")
    if not codecs:
        raise SitePackageError("at least one authored codec is required")
    if plans and not plans_module_path:
        raise SitePackageError("plans registrations require an authored plans.py")
    try:
        active_crawl_assessment = ActiveCrawlAssessment.model_validate(active_crawl)
    except ValueError as exc:
        raise SitePackageError("active_crawl assessment is invalid") from exc

    reserved_script_id = nonnegative_script_id(script_id)
    resolved_target_script_id = nonnegative_script_id(
        reserved_script_id if target_script_id is None else target_script_id
    )
    staging_package_dir = _materialization_dir(
        resolved_target_script_id,
        root=staging_root,
    )
    final_package_dir = _materialization_dir(
        resolved_target_script_id,
        root=final_root,
    )
    if final_package_dir.exists():
        raise SitePackageError(
            f"site package target already exists: {final_package_dir}"
        )
    ensure_package_dirs(staging_package_dir)
    script_sources = _script_sources(scripts)
    codec_sources = authored_codec_sources(script_sources, codecs)
    explicit_supersedes = normalize_crawler_supersedes(
        script_sources,
        crawler_supersedes or {},
    )
    if len(explicit_supersedes) > 1:
        raise SitePackageError(
            "package governance accepts one superseded crawler per materialization"
        )

    templates_by_stem: dict[str, Template] = {}
    prepared_crawlers: list[PreparedCrawler] = []
    for source_path in script_sources:
        codec_template = _prepare_crawler_files(
            package_dir=staging_package_dir,
            published_package_dir=final_package_dir,
            source_path=source_path,
            codec_source=codec_sources[source_path.stem],
            apex_hostname=apex_hostname,
            round_trip_samples_by_codec=round_trip_samples_by_codec,
            target_script_id=resolved_target_script_id,
        )
        prepared_crawlers.append(
            PreparedCrawler(
                draft_path=str(source_path),
                script_name=source_path.name,
                codec_relative=str(codec_relative_for_script(source_path.name)),
            )
        )
        templates_by_stem[source_path.stem] = codec_template

    write_text(
        staging_package_dir / "router.py",
        Path(router_path).read_text(encoding="utf-8"),
    )
    plan_registrations = _prepare_plans(
        package_dir=staging_package_dir,
        plans_module_path=plans_module_path,
        plans=plans or {},
    )
    periodic_entries = [
        plan.entry
        for plan in plan_registrations
        if plan.interval_seconds is not None
    ]
    if active_crawl_assessment.worthwhile and not periodic_entries:
        raise SitePackageError(
            "active_crawl worthwhile=true requires at least one plan with "
            "positive interval_seconds"
        )
    if not active_crawl_assessment.worthwhile and plan_registrations:
        raise SitePackageError(
            "active_crawl worthwhile=false requires plans to be empty"
        )
    assert_numbered_bijection(staging_package_dir)
    _ensure_package_assets(staging_package_dir)
    # These are fixed, code-owned empty scaffolds shared by every package in
    # this private review root. No authored or lease-specific bytes cross the
    # CAS boundary here; candidate files remain exclusively under staging_root.
    ensure_global_assets(final_root)
    return PreparedSitePackage(
        staging_package_dir=staging_package_dir,
        final_package_dir=final_package_dir,
        target_script_id=resolved_target_script_id,
        apex_hostname=str(apex_hostname),
        apex_domain_id=int(apex_domain_id),
        primary_reservation=PreparedScriptReservation(
            script_id=reserved_script_id,
            expected_draft_path=str(script_sources[0]),
            expected_status=ScriptStatus.TRIAL,
            expected_is_active=False,
        ),
        crawlers=tuple(prepared_crawlers),
        explicit_supersedes=tuple(sorted(explicit_supersedes.items())),
        templates_by_stem=dict(templates_by_stem),
        active_crawl=active_crawl_assessment,
        plan_registrations=tuple(plan_registrations),
        plans_module_name=(
            Path(plans_module_path).name if plans_module_path else None
        ),
        live_checks=tuple(live_checks or ()),
    )


def publish_prepared_site_package(
    db: Session,
    prepared: PreparedSitePackage,
) -> dict[str, object]:
    try:
        return _publish_prepared_site_package(db, prepared)
    except BaseException:
        # Crawler identities may have been flushed to finalize manifest IDs.
        # A root rollback prevents any caller from later committing those
        # provisional rows when file publication was incomplete or uncertain.
        db.rollback()
        raise


def _publish_prepared_site_package(
    db: Session,
    prepared: PreparedSitePackage,
) -> dict[str, object]:
    predecessor = lock_deployed_predecessor(
        db,
        apex_domain_id=prepared.apex_domain_id,
        apex_hostname=prepared.apex_hostname,
        target_script_id=prepared.target_script_id,
    )
    bindings = _bind_crawlers(db, prepared)
    explicit_supersedes = dict(prepared.explicit_supersedes)
    crawler_manifest = [
        CrawlerArtifactManifest(
            script_id=int(binding.row.id),
            script=binding.script_name,
            codec=binding.codec_relative,
            supersedes=explicit_supersedes.get(Path(binding.script_name).stem),
        )
        for binding in bindings
    ]
    _resolve_crawler_supersedes(
        crawlers=crawler_manifest,
        predecessor=predecessor,
    )
    governance_template = _governance_template_for_materialize(
        crawler_manifest,
        prepared.templates_by_stem,
    )
    if governance_template is None:  # pragma: no cover - prepare invariant
        raise SitePackageError("at least one authored crawler is required")
    manifest = SiteAiPackageManifest(
        apex_hostname=prepared.apex_hostname,
        apex_domain_id=prepared.apex_domain_id,
        script_id=prepared.target_script_id,
        crawlers=crawler_manifest,
        active_crawl=prepared.active_crawl,
        plans=list(prepared.plan_registrations),
        live_checks=list(prepared.live_checks),
        status="staging",
        entrypoints={"router": "router.py"},
    )
    manifest_bytes = (
        json.dumps(
            manifest.model_dump(mode="json", exclude_none=True),
            indent=2,
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")
    publish_directory_durably(
        prepared.staging_package_dir,
        prepared.final_package_dir,
        manifest_bytes=manifest_bytes,
    )
    package_dir = prepared.final_package_dir

    route_scripts: list[dict[str, object]] = []
    for binding in bindings:
        binding.row.script_path = binding.final_path
        route_scripts.append(
            {
                "script_id": int(binding.row.id),
                "script_path": binding.final_path,
                "package_relative_path": binding.script_name,
                "codec_relative_path": binding.codec_relative,
            }
        )
    _register_plans_script(
        db,
        package_dir=package_dir,
        target_script_id=prepared.target_script_id,
        plans_module_name=prepared.plans_module_name,
    )
    change_plan = governance_template.meta.get("change_plan")
    site_package, trial_run = create_staging_package(
        db,
        apex_domain_id=prepared.apex_domain_id,
        apex_hostname=safe_apex_folder(prepared.apex_hostname),
        script_id=prepared.target_script_id,
        package_dir=package_dir,
        manifest=manifest,
        template_meta=governance_template.meta,
        change_plan=change_plan if isinstance(change_plan, dict) else {},
    )
    db.flush()
    return {
        "script_id": int(route_scripts[0]["script_id"]),
        "target_script_id": prepared.target_script_id,
        "site_package_id": site_package.id,
        "trial_run_id": trial_run.id,
        "package_kind": "site_ai_apex_package",
        "apex_hostname": safe_apex_folder(prepared.apex_hostname),
        "folder_path": str(package_dir),
        "script_path": str(route_scripts[0]["script_path"]),
        "route_scripts": route_scripts,
        "router_path": str(package_dir / "router.py"),
        "codec_path": str(package_dir / prepared.crawlers[0].codec_relative),
        "codec_paths": [
            str(package_dir / crawler.codec_relative)
            for crawler in prepared.crawlers
        ],
        "manifest_path": str(package_dir / "manifest.json"),
        "active_crawl": prepared.active_crawl.model_dump(
            mode="json",
            exclude_none=True,
        ),
        "live_checks": [
            check.model_dump(mode="json") for check in manifest.live_checks
        ],
    }


def _bind_crawlers(
    db: Session,
    prepared: PreparedSitePackage,
) -> tuple[_CrawlerBinding, ...]:
    reservation = prepared.primary_reservation
    primary = (
        db.query(CrawlerScript)
        .filter(CrawlerScript.id == reservation.script_id)
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )
    if primary is None:
        raise LookupError(f"script not found: {reservation.script_id}")
    if (
        str(primary.script_path) != reservation.expected_draft_path
        or primary.status != reservation.expected_status
        or primary.is_active is not reservation.expected_is_active
    ):
        raise SitePackageError("primary crawler reservation changed before publication")
    if _crawler_has_durable_references(db, reservation.script_id):
        raise SitePackageError("primary crawler reservation is already in use")

    secondary_paths = [crawler.draft_path for crawler in prepared.crawlers[1:]]
    if secondary_paths:
        existing = (
            db.query(CrawlerScript)
            .filter(CrawlerScript.script_path.in_(secondary_paths))
            .order_by(CrawlerScript.id.asc())
            .populate_existing()
            .with_for_update()
            .all()
        )
        if existing:
            raise SitePackageError(
                "secondary crawler draft path already has a registered identity"
            )

    final_paths = [
        str(prepared.final_package_dir / crawler.script_name)
        for crawler in prepared.crawlers
    ]
    occupied = (
        db.query(CrawlerScript)
        .filter(CrawlerScript.script_path.in_(final_paths))
        .order_by(CrawlerScript.id.asc())
        .populate_existing()
        .with_for_update()
        .all()
    )
    if occupied:
        raise SitePackageError("crawler publication path already has an identity")

    secondary = [
        CrawlerScript(
            script_path=path,
            status=ScriptStatus.TRIAL,
            is_active=False,
        )
        for path in secondary_paths
    ]
    db.add_all(secondary)
    try:
        db.flush()
    except IntegrityError as exc:
        raise SitePackageError("crawler identity changed during publication") from exc

    rows = [primary, *secondary]
    script_ids = [int(row.id) for row in rows]
    if len(script_ids) != len(set(script_ids)):
        raise SitePackageError("package crawlers must have distinct script identities")
    return tuple(
        _CrawlerBinding(
            row=row,
            script_name=crawler.script_name,
            codec_relative=crawler.codec_relative,
            final_path=str(prepared.final_package_dir / crawler.script_name),
        )
        for row, crawler in zip(
            rows,
            prepared.crawlers,
            strict=True,
        )
    )


def _crawler_has_durable_references(db: Session, script_id: int) -> bool:
    checks = [
        exists(
            select(literal(1)).select_from(column.table).where(column == script_id)
        )
        for column in (
            ApexDomain.route_script_id,
            CrawlPlan.route_script_id,
            SiteAiPackage.script_id,
        )
    ]
    return (
        db.execute(select(literal(1)).where(or_(*checks)).limit(1)).first()
        is not None
    )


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


def _prepare_crawler_files(
    *,
    package_dir: Path,
    published_package_dir: Path | None,
    source_path: Path,
    codec_source: Path,
    apex_hostname: str,
    round_trip_samples_by_codec: dict[str, list[dict | str]] | None,
    target_script_id: int,
) -> Template:
    try:
        dest = resolve_under(package_dir, source_path.name, label="package script")
    except PathSafetyError as exc:
        raise SitePackageError(str(exc)) from exc
    _assert_append_only_name(
        target_script_id=target_script_id,
        relative_path=Path(source_path.name),
        staged_path=dest,
        published_path=(
            published_package_dir / source_path.name
            if published_package_dir is not None
            else None
        ),
    )
    write_text(dest, source_path.read_text(encoding="utf-8"))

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
        published_path=(
            published_package_dir / codec_rel
            if published_package_dir is not None
            else None
        ),
    )
    write_text(codec_dest, codec_html)
    return codec_template


def _assert_append_only_name(
    *,
    target_script_id: int,
    relative_path: Path,
    staged_path: Path,
    published_path: Path | None = None,
) -> None:
    production_path = site_package_dir(target_script_id) / relative_path
    if (
        staged_path.exists()
        or production_path.exists()
        or (published_path is not None and published_path.exists())
    ):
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


def _resolve_crawler_supersedes(
    *,
    crawlers: list[CrawlerArtifactManifest],
    predecessor: DeployedPackageLineage | None,
) -> None:
    declared = [crawler for crawler in crawlers if crawler.supersedes is not None]
    if predecessor is None:
        if declared:
            raise SitePackageError("crawler supersedes has no deployed predecessor")
        return

    if not declared and len(crawlers) == len(predecessor.active_crawlers) == 1:
        previous_id = int(predecessor.active_crawlers[0].script_id)
        if previous_id != int(crawlers[0].script_id):
            crawlers[0] = crawlers[0].model_copy(
                update={"supersedes": previous_id}
            )
            declared = [crawlers[0]]

    active_ids = predecessor.active_script_ids
    new_ids = {int(crawler.script_id) for crawler in crawlers}
    if any(
        int(crawler.supersedes) not in active_ids
        or int(crawler.supersedes) in new_ids
        for crawler in declared
    ):
        raise SitePackageError(
            "crawler supersedes does not name an active deployed predecessor"
        )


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
    return row


def _prepare_plans(
    *,
    package_dir: Path,
    plans_module_path: str | None,
    plans: dict[str, int | None | dict[str, object]],
) -> list[PlanRegistration]:
    """Copy plans.py and build its manifest declarations.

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
    return registrations


def _register_plans_script(
    db: Session,
    *,
    package_dir: Path,
    target_script_id: int,
    plans_module_name: str | None,
) -> None:
    if plans_module_name is None:
        return
    # plans.py is a stable package entrypoint, unlike numbered crawler
    # artifacts. Reusing the already-promoted row avoids a duplicate unique
    # script_path when a package is rewritten in place.
    production_dest = (
        site_package_dir(target_script_id).resolve(strict=False)
        / plans_module_name
    )
    existing = (
        db.query(CrawlerScript)
        .filter(CrawlerScript.script_path == str(production_dest))
        .one_or_none()
    )
    if existing is None:
        _script_for_path(db, str(package_dir / plans_module_name))


__all__ = [
    "PreparedSitePackage",
    "materialize_site_package",
    "prepare_site_package",
    "publish_prepared_site_package",
]
