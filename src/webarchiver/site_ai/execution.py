from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialExecutionError,
)
from webarchiver.db.models import ApexDomain, CrawlerScript, SiteAiPackage
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.script_runtime.loader import ScriptNotFoundError
from webarchiver.site_ai import execution_assertions
from webarchiver.site_ai.codec_loader import load_template_contract
from webarchiver.site_ai.contracts import PRODUCTION_PACKAGE_STATUSES, RenderResult
from webarchiver.site_ai.package_governance import record_production_success
from webarchiver.site_ai.trial_governance import (
    candidate_package_for_apex,
    current_trial_run,
    freeze_package_for_failure,
    frozen_package_for_apex,
    latest_trial_run,
    package_for_script,
    record_trial_failure,
    record_trial_success,
    staging_package_for_apex,
)
from webarchiver.site_ai.package_runtime import (
    package_dir_from_script_path,
    render_url as render_site_package_url,
)
from webarchiver.site_ai.production_review import run_due_production_review
from webarchiver.site_ai.records import (
    PRODUCTION_STAGE,
    STAGING_STAGE,
    record_views_from_result,
    store_record_views,
)
from webarchiver.site_ai.routing import route_script_id_for_apex
from webarchiver.site_ai.runtime_assertions import (
    SiteAiAssertionError,
    assert_artifact_refs,
    assert_render_contains_record,
    assert_route_resolved,
)
from webarchiver.storage.factory import build_artifact_storage


ExecuteWithScript = Callable[..., ScriptExecutionResult]


@dataclass(slots=True)
class SiteAiRouteSelection:
    route_name: str
    script: CrawlerScript


class SiteAiExecutionService:
    def __init__(
        self,
        *,
        load_script_module_fn: Callable[[str], Any],
        execute_with_script: ExecuteWithScript,
        production_review_runner: Callable[[Session, SiteAiPackage], Any] | None = None,
        artifact_storage_factory: Callable[[], Any] = build_artifact_storage,
    ) -> None:
        self._load_script_module = load_script_module_fn
        self._execute_with_script = execute_with_script
        self._production_review_runner = production_review_runner
        self._artifact_storage_factory = artifact_storage_factory

    def execute_controlled_apex(
        self,
        db: Session,
        *,
        apex: ApexDomain,
        url: str,
    ) -> ScriptExecutionResult | TrialBlockedResult | None:
        if not isinstance(db, Session):
            return None

        staging = staging_package_for_apex(db, apex.id)
        if staging is not None:
            return self.execute_package(db, url=url, package=staging, stage=STAGING_STAGE)

        candidate = candidate_package_for_apex(db, apex.id)
        if candidate is not None:
            trial = latest_trial_run(db, candidate)
            return TrialBlockedResult(
                package_id=candidate.id,
                trial_run_id=trial.id,
                url=url,
                reason="site_ai_candidate_pending_review",
            )

        frozen = frozen_package_for_apex(db, apex.id)
        if frozen is not None and getattr(apex, "status", None) == "paused":
            trial = latest_trial_run(db, frozen)
            return TrialBlockedResult(
                package_id=frozen.id,
                trial_run_id=trial.id,
                url=url,
                reason="site_ai_apex_frozen",
            )
        return None

    def try_execute_route_script(
        self,
        db: Session,
        *,
        apex: ApexDomain,
        url: str,
    ) -> ScriptExecutionResult | None:
        if not isinstance(db, Session):
            return None
        route_script_id = route_script_id_for_apex(apex)
        if not route_script_id:
            return None
        script = db.query(CrawlerScript).filter(CrawlerScript.id == route_script_id).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Apex route script not registered: {route_script_id}")
        package = package_for_script(db, script.id) if isinstance(db, Session) else None
        if package is not None and package.status in PRODUCTION_PACKAGE_STATUSES:
            return self.execute_package(db, url=url, package=package, stage=PRODUCTION_STAGE)
        return None

    def execute_package(
        self,
        db: Session,
        *,
        url: str,
        package: SiteAiPackage,
        stage: str,
    ) -> ScriptExecutionResult:
        trial = current_trial_run(db, package) if stage == STAGING_STAGE else None
        try:
            selection = self.route_package_script(db, package=package, url=url)
            script = selection.script
            contract = load_template_contract(Path(package.package_path), script_path=script.script_path)
            trial_context = (
                self.trial_context(db, package=package, trial=trial)
                if stage == STAGING_STAGE and trial is not None
                else nullcontext()
            )
            with trial_context:
                result = self._execute_with_script(
                    db,
                    url=url,
                    script_id=script.id,
                    script_path=script.script_path,
                    is_trial=stage == STAGING_STAGE,
                    trial_run_id=trial.id if trial is not None else None,
                )
            records = store_site_ai_result(
                db,
                url=url,
                package=package,
                contract=contract,
                result=result,
                stage=stage,
                staging_run_id=package.staging_run_id or "",
                route_name=selection.route_name,
                script_id=script.id,
                script_path=script.script_path,
                artifact_storage_factory=self._artifact_storage_factory,
            )
            if stage == STAGING_STAGE and trial is not None:
                record_trial_success(db, package=package, trial=trial)
                result.trial_run_id = trial.id
            elif stage == PRODUCTION_STAGE:
                record_production_success(db, package=package)
                if (package.review_checkpoint_json or {}).get("action") == "llm_review_due":
                    runner = self._production_review_runner
                    if runner is None:
                        run_due_production_review(db, package=package)
                    else:
                        runner(db, package)
            result.result = site_ai_public_result(
                result.result or {},
                record_count=len(records),
                package=package,
                stage=stage,
            )
            return result
        except Exception as exc:
            if stage == STAGING_STAGE and trial is not None:
                record_trial_failure(db, package=package, trial=trial, failure=exc)
                raise TrialExecutionError(
                    package_id=package.id,
                    trial_run_id=trial.id,
                    url=url,
                    error_kind=str(getattr(exc, "failure_kind", type(exc).__name__)),
                ) from exc
            freeze_package_for_failure(db, package=package, failure=exc)
            raise

    def trial_context(self, db: Session, *, package: SiteAiPackage, trial: Any):
        bind = db.get_bind()
        if bind is None or bind.dialect.name != "postgresql":
            return nullcontext()
        staging = RoutePackageTrialStaging()
        schema = staging.schema_name(package.id, trial.id)
        staging.create_trial_schema(db, schema)
        return staging.execution_context(db, schema)

    def route_package_script(self, db: Session, *, package: SiteAiPackage, url: str) -> SiteAiRouteSelection:
        router_path = str(Path(package.package_path) / "router.py")
        router_mod = self._load_script_module(router_path)
        route_url = getattr(router_mod, "route_url", None)
        if not callable(route_url):
            raise ScriptNotFoundError("site AI package router.py must define route_url")
        script_path = route_url(url)
        assert_route_resolved(url, script_path)
        package_root = Path(package.package_path).resolve(strict=False)
        resolved_path = _resolve_routed_script_path(package_root, script_path)
        try:
            resolved_path.relative_to(package_root)
        except ValueError:
            raise SiteAiAssertionError(
                "site AI router selected a script outside the package",
                failure_kind="unknown_route",
                evidence={"url": url, "status": "unrouted", "script_path": str(script_path)},
            )
        if resolved_path.suffix != ".py":
            raise SiteAiAssertionError(
                "site AI router selected a non-Python script",
                failure_kind="unknown_route",
                evidence={"url": url, "status": "unrouted", "script_path": str(script_path)},
            )
        resolved = str(resolved_path)
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == resolved).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for path: {resolved}")
        return SiteAiRouteSelection(route_name=resolved_path.stem, script=script)


def store_site_ai_result(
    db: Session,
    *,
    url: str,
    package: SiteAiPackage,
    contract: Any,
    result: ScriptExecutionResult,
    stage: str,
    staging_run_id: str,
    route_name: str,
    script_id: int,
    script_path: str,
    artifact_storage_factory: Callable[[], Any] = build_artifact_storage,
) -> list[dict[str, Any]]:
    payload = dict(result.result or {})
    assert_html = payload.pop("_site_ai_assert_html", None)
    codec_assert = payload.pop("_site_ai_codec_assert", None)
    storage_kind = str(payload.pop("_site_ai_storage_kind", "capture_artifact") or "capture_artifact")
    result.result = payload
    platform_codec_assert = execution_assertions.assert_codec_capture(
        db,
        url=url,
        package=package,
        capture_kind=result.capture_kind,
        capture_id=result.capture_id,
        script_path=script_path,
        artifact_storage_factory=artifact_storage_factory,
        fallback_payload=codec_assert if isinstance(codec_assert, dict) else None,
        fallback_html=assert_html if isinstance(assert_html, str) else None,
    )
    codec_assert = platform_codec_assert or codec_assert
    if storage_kind != "capture_artifact":
        render_site_package_url(package.package_path, url, db=db, stage=stage)
        return []
    records = record_views_from_result(payload, url=url)
    if isinstance(codec_assert, dict):
        records = execution_assertions.records_with_codec_extraction(
            records,
            codec_assert,
            payload=payload,
            url=url,
            script_id=script_id,
        )
    if not records and contract.record_identity.url_to_record_cardinality != "none":
        raise SiteAiAssertionError(
            "site AI script produced no record_view rows",
            failure_kind="record_assert_fail",
            evidence={"url": url, "package_id": package.id},
        )
    if isinstance(codec_assert, dict):
        execution_assertions.assert_codec_result(
            codec_assert,
            url=url,
            package=package,
            capture={
                "capture_kind": result.capture_kind,
                "capture_id": result.capture_id,
                "artifact_id": execution_assertions.artifact_id_from_ref(payload.get("artifact_id")),
            },
        )
    codec_quality = execution_assertions.codec_quality(codec_assert) if isinstance(codec_assert, dict) else None
    for record in records:
        if codec_quality:
            record["_codec_quality"] = codec_quality
        assert_artifact_refs(record, contract, artifact_exists=lambda ref: execution_assertions.artifact_exists(db, ref))
    store_record_views(
        db,
        package=package,
        contract=contract,
        records=records,
        stage=stage,
        staging_run_id=staging_run_id if stage == STAGING_STAGE else "",
        script_id=script_id,
    )
    render = render_site_package_url(package.package_path, url, db=db, stage=stage)
    for record in records:
        assert_render_contains_record(render, record, contract)
    return records


def site_ai_public_result(
    payload: dict[str, object],
    *,
    record_count: int,
    package: SiteAiPackage,
    stage: str,
) -> dict[str, object]:
    public = {key: value for key, value in payload.items() if not str(key).startswith("_site_ai_")}
    public["site_ai"] = {
        "package_id": package.id,
        "stage": stage,
        "status": package.status,
        "record_view_count": record_count,
        "staging_run_id": package.staging_run_id if stage == STAGING_STAGE else None,
    }
    return public


def approved_package_for_url(
    db: Session,
    url: str,
    *,
    extract_apex_domain_fn: Callable[[str], str],
) -> SiteAiPackage | None:
    if not isinstance(db, Session):
        return None
    apex = extract_apex_domain_fn(url)
    apex_row = (
        db.query(ApexDomain)
        .filter(ApexDomain.apex_hostname == apex, ApexDomain.is_deleted.is_(False))
        .one_or_none()
    )
    if apex_row is None:
        return None
    route_script_id = route_script_id_for_apex(apex_row)
    if not route_script_id:
        return None
    script = db.query(CrawlerScript).filter(CrawlerScript.id == route_script_id).one_or_none()
    if script is None:
        return None
    package = package_for_script(db, script.id)
    if package is not None and package.status in PRODUCTION_PACKAGE_STATUSES:
        return package
    return None


def render_site_ai_package(db: Session, *, package: SiteAiPackage, url: str) -> RenderResult:
    render_db = db if isinstance(db, Session) else None
    return render_site_package_url(Path(package.package_path), url, db=render_db, stage=PRODUCTION_STAGE)


def render_stage_for_no_script() -> str:
    return PRODUCTION_STAGE


def render_site_ai_url(
    db: Session,
    *,
    url: str,
    extract_apex_domain_fn: Callable[[str], str],
) -> RenderResult:
    apex = extract_apex_domain_fn(url)
    apex_row = (
        db.query(ApexDomain)
        .filter(ApexDomain.apex_hostname == apex, ApexDomain.is_deleted.is_(False))
        .one_or_none()
    )
    if apex_row is None:
        raise ScriptNotFoundError(f"Apex domain is not registered: {apex}")
    route_script_id = route_script_id_for_apex(apex_row)
    if not route_script_id:
        raise ScriptNotFoundError(f"Apex domain is not routed to a site AI package: {apex}")
    script = db.query(CrawlerScript).filter(CrawlerScript.id == route_script_id).one_or_none()
    if script is None:
        raise ScriptNotFoundError(f"Apex route script not registered: {route_script_id}")
    package = package_for_script(db, script.id) if isinstance(db, Session) else None
    if package is not None and package.status not in PRODUCTION_PACKAGE_STATUSES:
        raise ScriptNotFoundError(f"Apex domain has no approved site AI package: {apex}")
    if package is not None:
        return render_site_ai_package(db, package=package, url=url)
    package_dir = package_dir_from_script_path(script.script_path)
    render_db = db if isinstance(db, Session) else None
    return render_site_package_url(package_dir, url, db=render_db, stage=PRODUCTION_STAGE)


def _resolve_routed_script_path(package_root: Path, script_path: object) -> Path:
    raw = Path(str(script_path)).expanduser()
    return raw.resolve(strict=False) if raw.is_absolute() else (package_root / raw).resolve(strict=False)


__all__ = [
    "SiteAiExecutionService",
    "SiteAiRouteSelection",
    "approved_package_for_url",
    "render_site_ai_package",
    "render_stage_for_no_script",
    "render_site_ai_url",
    "site_ai_public_result",
    "store_site_ai_result",
]
