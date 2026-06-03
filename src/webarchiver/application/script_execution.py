from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from fnmatch import fnmatch
from urllib.parse import urlparse
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, Artifact, CrawlerScript, GetCapture, PostCapture, SiteAiPackage
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.route_packages import _get_registry
from webarchiver.route_packages.service import RoutePackageService
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.script_runtime.loader import ScriptNotFoundError, get_script_root, load_script_module
from webarchiver.settings import get_settings
from webarchiver.site_ai.package_runtime import (
    package_dir_from_script_path,
    render_url as render_site_package_url,
)
from webarchiver.site_ai.routing import route_script_id_for_apex
from webarchiver.site_ai.contracts import RenderResult
from webarchiver.site_ai.governance import (
    candidate_package_for_apex,
    current_trial_run,
    freeze_package_for_failure,
    frozen_package_for_apex,
    latest_trial_run,
    package_for_script,
    record_production_success,
    record_trial_failure,
    record_trial_success,
    staging_package_for_apex,
)
from webarchiver.site_ai.records import (
    PRODUCTION_STAGE,
    STAGING_STAGE,
    record_views_from_result,
    store_record_views,
)
from webarchiver.site_ai.runtime_assertions import (
    SiteAiAssertionError,
    assert_known_route,
    assert_artifact_refs,
    assert_html_structure,
    assert_render_contains_record,
)
from webarchiver.site_ai.site_packages import load_extraction_contract
from webarchiver.site_ai.production_review import run_due_production_review
from webarchiver.worker.contracts import CaptureRequest, TrialCaptureRequest
from webarchiver.worker.service import WorkerExecutionService


@dataclass(slots=True)
class ScriptExecutionResult:
    script_path: str
    capture_id: int
    capture_kind: str
    script_id: int
    result: dict | None = None
    is_trial: bool = False
    trial_run_id: int | None = None
    worker_logs: list[dict[str, object]] = field(default_factory=list)


@dataclass(slots=True)
class TrialBlockedResult:
    package_id: int
    trial_run_id: int
    url: str
    reason: str = "trial_quota_exhausted"


@dataclass(slots=True)
class TrialCapturedResult:
    package_id: int
    trial_run_id: int
    status: str = "trial_captured"


class TrialClaimContractError(RuntimeError):
    pass


class TrialWorkerExecutionFailed(RuntimeError):
    def __init__(self, error_kind: str) -> None:
        super().__init__(error_kind)
        self.error_kind = error_kind


class TrialExecutionError(RuntimeError):
    def __init__(
        self,
        *,
        package_id: int,
        trial_run_id: int,
        url: str,
        error_kind: str,
    ) -> None:
        super().__init__(f"Trial execution failed for package {package_id} run {trial_run_id}: {error_kind}")
        self.package_id = package_id
        self.trial_run_id = trial_run_id
        self.url = url
        self.error_kind = error_kind
        self.reason = "trial_execution_failed"


@dataclass(slots=True)
class SiteAiRouteSelection:
    route_name: str
    script: CrawlerScript


def _artifact_id_from_ref(ref: object) -> int | None:
    if isinstance(ref, bool):
        return None
    if isinstance(ref, int) and ref > 0:
        return ref
    if isinstance(ref, dict):
        return _artifact_id_from_ref(ref.get("artifact_id"))
    if isinstance(ref, str) and ref.startswith("artifact-pack://"):
        parts = ref.removeprefix("artifact-pack://").split("/", 1)
        try:
            return int(parts[0])
        except (TypeError, ValueError):
            return None
    return None


class ScriptExecutionService:
    def __init__(
        self,
        *,
        worker_execution: WorkerExecutionService | None = None,
        route_package_service: RoutePackageService | None = None,
        trial_staging: RoutePackageTrialStaging | None = None,
        registry_getter: Callable[[], Any] = _get_registry,
        extract_apex_domain_fn: Callable[[str], str] = extract_apex_domain,
        load_script_module_fn: Callable[[str], Any] = load_script_module,
        get_script_root_fn: Callable[[], Path] = get_script_root,
        settings_provider: Callable[[], Any] = get_settings,
        worker_execution_factory: Callable[[], WorkerExecutionService] = WorkerExecutionService,
        production_review_runner: Callable[[Session, SiteAiPackage], Any] | None = None,
    ) -> None:
        self.route_package_service = route_package_service or RoutePackageService()
        self.trial_staging = trial_staging or RoutePackageTrialStaging()
        self.worker_execution = worker_execution
        self._registry_getter = registry_getter
        self._extract_apex_domain = extract_apex_domain_fn
        self._load_script_module = load_script_module_fn
        self._get_script_root = get_script_root_fn
        self._settings_provider = settings_provider
        self._worker_execution_factory = worker_execution_factory
        self._production_review_runner = production_review_runner

    def execute_url(
        self,
        db: Session,
        url: str,
        *,
        url_id: int | None = None,
    ) -> ScriptExecutionResult | TrialBlockedResult | TrialCapturedResult:
        apex = self._extract_apex_domain(url)
        apex_row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        if apex_row is not None:
            site_ai_result = self._execute_site_ai_controlled_apex(db, apex=apex_row, url=url)
            if site_ai_result is not None:
                return site_ai_result
            route_script_id = route_script_id_for_apex(apex_row)
            if route_script_id:
                script = db.query(CrawlerScript).filter(CrawlerScript.id == route_script_id).one_or_none()
                if script is None:
                    raise ScriptNotFoundError(f"Apex route script not registered: {route_script_id}")
                package = package_for_script(db, script.id) if isinstance(db, Session) else None
                if package is not None and package.status in {"approved", "autonomous"}:
                    return self._execute_site_ai_package(db, url=url, package=package, stage=PRODUCTION_STAGE)
                return self.execute_with_script(db, url=url, script_id=script.id)
            selection = self._registry_getter().resolve(apex_row.id)
            if selection is not None:
                if selection.status == "trial":
                    claim = self.route_package_service.claim_trial_execution(
                        db,
                        package_id=selection.package_id,
                        url=url,
                        url_id=url_id,
                    )
                    if not claim.allowed:
                        if claim.trial_run is None:
                            raise TrialClaimContractError("Trial claim missing blocked execution metadata")
                        return TrialBlockedResult(
                            package_id=selection.package_id,
                            trial_run_id=claim.trial_run.id,
                            url=claim.blocked_url or url,
                        )
                    if claim.trial_run is None:
                        raise TrialClaimContractError("Trial claim missing trial run metadata")
                    try:
                        result = self._execute_route_package_selection(
                            db,
                            url=url,
                            selection=selection,
                            is_trial=True,
                            trial_run_id=claim.trial_run.id,
                            trial_schema_name=self.route_package_service.trial_schema_name(claim.trial_run),
                        )
                    except TrialClaimContractError:
                        raise
                    except Exception as exc:
                        error_kind = str(getattr(exc, "error_kind", type(exc).__name__))
                        self.route_package_service.record_trial_execution_result(
                            db,
                            package_id=selection.package_id,
                            trial_run_id=claim.trial_run.id,
                            success=False,
                            error_kind=error_kind,
                        )
                        raise TrialExecutionError(
                            package_id=selection.package_id,
                            trial_run_id=claim.trial_run.id,
                            url=url,
                            error_kind=error_kind,
                        ) from exc
                    self.route_package_service.record_trial_execution_result(
                        db,
                        package_id=selection.package_id,
                        trial_run_id=claim.trial_run.id,
                        success=True,
                    )
                    return result
                if selection.status != "active":
                    raise ValueError(f"Unsupported route package selection status: {selection.status}")

                return self._execute_route_package_selection(db, url=url, selection=selection)
        script_path = str(self._get_script_root() / "domain" / "requests_baseline.py")
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Baseline script not registered for path: {script_path}")
        return self.execute_with_script(db, url=url, script_id=script.id)

    def _execute_site_ai_controlled_apex(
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
            return self._execute_site_ai_package(db, url=url, package=staging, stage=STAGING_STAGE)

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

    def _execute_site_ai_package(
        self,
        db: Session,
        *,
        url: str,
        package: SiteAiPackage,
        stage: str,
    ) -> ScriptExecutionResult:
        contract = load_extraction_contract(Path(package.package_path))
        trial = current_trial_run(db, package) if stage == STAGING_STAGE else None
        try:
            selection = self._route_site_ai_package_script(db, package=package, contract=contract, url=url)
            script = selection.script
            result = self.execute_with_script(
                db,
                url=url,
                script_id=script.id,
                script_path=script.script_path,
                is_trial=stage == STAGING_STAGE,
                trial_run_id=trial.id if trial is not None else None,
            )
            records = self._store_site_ai_result(
                db,
                url=url,
                package=package,
                contract=contract,
                result=result,
                stage=stage,
                staging_run_id=package.staging_run_id or "",
                route_name=selection.route_name,
                script_id=script.id,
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
            result.result = self._site_ai_public_result(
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

    def _route_site_ai_package_script(self, db: Session, *, package: SiteAiPackage, contract: Any, url: str) -> SiteAiRouteSelection:
        route = _contract_route_for_url(contract, url)
        assert_known_route(url, route.name if route is not None else None, contract)
        router_path = str(Path(package.package_path) / "router.py")
        router_mod = self._load_script_module(router_path)
        route_url = getattr(router_mod, "route_url", None)
        if not callable(route_url):
            raise ScriptNotFoundError("site AI package router.py must define route_url")
        script_path = route_url(url)
        if not isinstance(script_path, str) or not script_path.strip():
            raise ScriptNotFoundError("site AI package router returned an empty script path")
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for path: {script_path}")
        expected_path = str((Path(package.package_path) / route.extractor).resolve(strict=False)) if route is not None else None
        actual_path = str(Path(script.script_path).resolve(strict=False))
        if expected_path is not None and actual_path != expected_path:
            raise SiteAiAssertionError(
                "site AI router selected a script outside the contract route",
                failure_kind="unknown_route",
                evidence={"url": url, "route_name": route.name, "expected_script_path": expected_path, "actual_script_path": actual_path},
            )
        return SiteAiRouteSelection(route_name=route.name if route is not None else "", script=script)

    def _store_site_ai_result(
        self,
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
    ) -> list[dict[str, Any]]:
        payload = dict(result.result or {})
        assert_html = payload.pop("_site_ai_assert_html", None)
        storage_kind = str(payload.pop("_site_ai_storage_kind", "capture_artifact") or "capture_artifact")
        result.result = payload
        if storage_kind != "capture_artifact":
            # The script persisted its own useful data (custom_table / artifact_only),
            # so there are no platform record_view rows to assert or store. Still exercise
            # the package render so the trial proves the URL renders from the script's own
            # store (render_site_package_url returns a validated, non-empty RenderResult).
            render_site_package_url(package.package_path, url, db=db, stage=stage)
            return []
        records = record_views_from_result(payload, url=url)
        if not records and contract.record_identity.url_to_record_cardinality != "none":
            raise SiteAiAssertionError(
                "site AI script produced no record_view rows",
                failure_kind="record_assert_fail",
                evidence={"url": url, "package_id": package.id},
            )
        for record in records:
            if isinstance(assert_html, str) and assert_html.strip():
                _assert_route_shape(assert_html, route_name=route_name, contract=contract)
                assert_html_structure(assert_html, record, contract)
            assert_artifact_refs(record, contract, artifact_exists=lambda ref: self._site_ai_artifact_exists(db, ref))
        store_record_views(
            db,
            package=package,
            contract=contract,
            records=records,
            stage=stage,
            staging_run_id=staging_run_id if stage == STAGING_STAGE else "",
            script_id=script_id,
        )
        # Render assert must exercise the package's routed render script for
        # both stages, so the assertion validates exactly what review preview and
        # user queries (render_site_ai_url) will serve. The production record_view
        # rows were just stored and flushed above, so render_url can read them back.
        render = render_site_package_url(package.package_path, url, db=db, stage=stage)
        for record in records:
            assert_render_contains_record(render, record, contract)
        return records

    def _site_ai_artifact_exists(self, db: Session, ref: object) -> bool:
        artifact_id = _artifact_id_from_ref(ref)
        if artifact_id is None:
            return True
        return (
            db.query(Artifact)
            .filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False))
            .one_or_none()
            is not None
        )

    def _site_ai_public_result(
        self,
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

    def _execute_route_package_selection(
        self,
        db: Session,
        *,
        url: str,
        selection: Any,
        is_trial: bool = False,
        trial_run_id: int | None = None,
        trial_schema_name: str | None = None,
    ) -> ScriptExecutionResult | TrialCapturedResult:
        if is_trial:
            if trial_run_id is None or trial_schema_name is None:
                raise TrialClaimContractError("Trial claim missing trial run metadata")
            settings = self._settings_provider()
            if settings.enable_trial_db_role_isolation:
                trial_database_url = settings.trial_database_url
                if not trial_database_url:
                    raise RuntimeError("trial_database_url is required when enable_trial_db_role_isolation is true")
                return self._execute_trial_capture_with_worker(
                    db,
                    url=url,
                    package_id=selection.package_id,
                    package_folder_id=selection.folder_id,
                    trial_run_id=trial_run_id,
                    trial_schema_name=trial_schema_name,
                    trial_database_url=trial_database_url,
                )
        router_path = str(self._get_script_root() / str(selection.folder_id) / "router.py")
        router_mod = self._load_script_module(router_path)
        script_path = router_mod.route_url(url)
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for path: {script_path}")
        if is_trial:
            with self.trial_staging.execution_context(db, schema_name=trial_schema_name):
                return self.execute_with_script(
                    db,
                    url=url,
                    script_id=script.id,
                    script_path=script.script_path,
                    is_trial=True,
                    trial_run_id=trial_run_id,
                )
        return self.execute_with_script(db, url=url, script_id=script.id)

    def _execute_trial_capture_with_worker(
        self,
        db: Session,
        *,
        url: str,
        package_id: int,
        package_folder_id: int,
        trial_run_id: int,
        trial_schema_name: str,
        trial_database_url: str,
    ) -> TrialCapturedResult:
        script_id_by_path = self._script_ids_for_package_folder(db, package_folder_id=package_folder_id)
        request = TrialCaptureRequest(
            url=url,
            package_folder_id=package_folder_id,
            script_id_by_path=script_id_by_path,
            trial_schema_name=trial_schema_name,
            trial_database_url=trial_database_url,
        )
        if self.worker_execution is not None:
            worker_result = self.worker_execution.execute_trial_capture(request)
        else:
            with self._worker_execution_factory() as worker:
                worker_result = worker.execute_trial_capture(request)
        if not worker_result.ok:
            raise TrialWorkerExecutionFailed("trial_worker_failed")
        return TrialCapturedResult(
            package_id=package_id,
            trial_run_id=trial_run_id,
        )

    def _script_ids_for_package_folder(self, db: Session, *, package_folder_id: int) -> dict[str, int]:
        package_root = (self._get_script_root() / str(package_folder_id)).resolve(strict=False)
        rows = db.query(CrawlerScript).filter(CrawlerScript.script_path.like(f"{package_root}/%")).all()
        script_id_by_path: dict[str, int] = {}
        for row in rows:
            canonical_path = str(Path(row.script_path).resolve(strict=False))
            try:
                Path(canonical_path).relative_to(package_root)
            except ValueError:
                continue
            script_id_by_path[canonical_path] = row.id
        return script_id_by_path

    def execute_with_script(
        self,
        db: Session,
        *,
        url: str,
        script_id: int,
        script_path: str | None = None,
        is_trial: bool = False,
        trial_run_id: int | None = None,
        use_worker: bool = False,
    ) -> ScriptExecutionResult:
        if script_path is None:
            script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
            if script is None:
                raise ScriptNotFoundError(f"Unknown script id: {script_id}")
            script_path = script.script_path
        if use_worker:
            return self._execute_capture_with_worker(
                url=url,
                script_id=script_id,
                script_path=script_path,
                is_trial=is_trial,
                trial_run_id=trial_run_id,
            )
        module = self._load_script_module(script_path)
        result = module.capture_url(script_id=script_id, url=url)
        capture_kind = result.get("capture_kind")
        capture_id = result.get("capture_id")
        if not capture_kind or capture_id is None:
            raise ScriptNotFoundError("Script did not return required capture_id and capture_kind")
        return ScriptExecutionResult(
            script_path=module.__file__ or "",
            capture_id=int(capture_id),
            capture_kind=str(capture_kind),
            script_id=script_id,
            result=result,
            is_trial=is_trial,
            trial_run_id=trial_run_id,
        )

    def _execute_capture_with_worker(
        self,
        *,
        url: str,
        script_id: int,
        script_path: str,
        is_trial: bool,
        trial_run_id: int | None,
    ) -> ScriptExecutionResult:
        request = CaptureRequest(url=url, script_id=script_id)
        if self.worker_execution is not None:
            worker_result = self.worker_execution.execute_capture(request)
        else:
            with self._worker_execution_factory() as worker:
                worker_result = worker.execute_capture(request)
        if not worker_result.ok:
            raise RuntimeError("capture_worker_failed")
        result = worker_result.payload or {}
        capture_kind = result.get("capture_kind")
        capture_id = result.get("capture_id")
        if not capture_kind or capture_id is None:
            raise ScriptNotFoundError("Script did not return required capture_id and capture_kind")
        return ScriptExecutionResult(
            script_path=script_path,
            capture_id=int(capture_id),
            capture_kind=str(capture_kind),
            script_id=script_id,
            result=result,
            is_trial=is_trial,
            trial_run_id=trial_run_id,
            worker_logs=list(worker_result.logs),
        )

    def render_capture(self, db: Session, *, capture_kind: str, capture_id: int) -> str:
        if capture_kind == "get":
            capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
        else:
            capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
        if capture is None:
            raise ScriptNotFoundError(f"Capture not found: {capture_kind}:{capture_id}")
        script = db.query(CrawlerScript).filter(CrawlerScript.id == capture.script_id).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not found for capture: {capture_kind}:{capture_id}")
        module = self._load_script_module(script.script_path)
        return module.render_view(capture_id)

    def render(self, db: Session, *, url: str) -> RenderResult:
        """Permissive per-URL render (primary interface).

        Resolves who owns the URL the same way capture does: a scripted apex
        with an approved/autonomous package renders through that package; any
        other URL falls back to the no-script baseline render (latest capture).
        """
        package = self._approved_package_for_url(db, url)
        if package is not None:
            return self._render_site_ai_package(db, package=package, url=url)
        return self._render_no_script(db, url=url)

    def render_site_ai_url(self, db: Session, *, url: str) -> RenderResult:
        apex = self._extract_apex_domain(url)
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
        if package is not None and package.status not in {"approved", "autonomous"}:
            raise ScriptNotFoundError(f"Apex domain has no approved site AI package: {apex}")
        if package is not None:
            return self._render_site_ai_package(db, package=package, url=url)
        package_dir = package_dir_from_script_path(script.script_path)
        render_db = db if isinstance(db, Session) else None
        return render_site_package_url(package_dir, url, db=render_db, stage=PRODUCTION_STAGE)

    def _approved_package_for_url(self, db: Session, url: str) -> SiteAiPackage | None:
        if not isinstance(db, Session):
            return None
        apex = self._extract_apex_domain(url)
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
        if package is not None and package.status in {"approved", "autonomous"}:
            return package
        return None

    def _render_site_ai_package(self, db: Session, *, package: SiteAiPackage, url: str) -> RenderResult:
        contract = load_extraction_contract(Path(package.package_path))
        route = _contract_route_for_url(contract, url)
        assert_known_route(url, route.name if route is not None else None, contract)
        render_db = db if isinstance(db, Session) else None
        return render_site_package_url(Path(package.package_path), url, db=render_db, stage=PRODUCTION_STAGE)

    def _render_no_script(self, db: Session, *, url: str) -> RenderResult:
        baseline_path = str(self._get_script_root() / "domain" / "requests_baseline.py")
        module = self._load_script_module(baseline_path)
        render_fn = getattr(module, "render", None)
        if not callable(render_fn):
            raise ScriptNotFoundError("baseline script must define render")
        render_db = db if isinstance(db, Session) else None
        result = render_fn(url, db=render_db, stage=PRODUCTION_STAGE)
        return result if isinstance(result, RenderResult) else RenderResult.model_validate(result)


def _contract_route_for_url(contract: Any, url: str) -> Any | None:
    parsed = urlparse(url)
    candidates = [url, parsed.path or "/"]
    for route in contract.routes:
        patterns = route.url_patterns or ["*"]
        if any(_pattern_matches(candidate, pattern) for pattern in patterns for candidate in candidates):
            return route
    return None


def _pattern_matches(value: str, pattern: str) -> bool:
    text = str(pattern or "").strip()
    if not text:
        return False
    if text == "*":
        return True
    if fnmatch(value, text):
        return True
    if text.startswith("/") and fnmatch(urlparse(value).path or "/", text):
        return True
    return False


def _assert_route_shape(html: str, *, route_name: str, contract: Any) -> None:
    route = next((item for item in contract.routes if item.name == route_name), None)
    selectors = getattr(route, "required_selectors", []) if route is not None else []
    if not selectors:
        return
    from webarchiver.parsing.html import parse_html

    tree = parse_html(html)
    missing = [selector for selector in selectors if tree.css_first(selector) is None]
    if missing:
        raise SiteAiAssertionError(
            "route required selectors are missing",
            failure_kind="structure_assert_fail",
            evidence={"route_name": route_name, "missing_selectors": missing},
        )
