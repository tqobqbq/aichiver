from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.bootstrap import ensure_default_route_script_registration
from webarchiver.db.models import (
    ApexDomain,
    CrawlerScript,
    GetCapture,
    GetUrl,
    PostCapture,
)
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.binding import RecordedCapture, ScriptRuntime, bind_runtime
from webarchiver.script_runtime.contracts import ResourceResponse
from webarchiver.script_runtime.loader import ScriptNotFoundError, get_script_root, load_script_module
from webarchiver.script_runtime.routing import RouteResolver
from webarchiver.settings import get_settings
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
)
from webarchiver.site_ai.contracts import RenderResult
from webarchiver.site_ai.execution import (
    SiteAiExecutionService,
    approved_package_for_url,
    render_site_ai_package,
    render_stage_for_no_script,
    render_site_ai_url as render_site_ai_url_via_package,
)
from webarchiver.site_ai.routing import DEFAULT_ROUTE_SCRIPT_ID, route_script_id_for_apex
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.shared import persisted_url_identity
from webarchiver.worker.contracts import CaptureRequest
from webarchiver.worker.service import WorkerExecutionService


class ScriptExecutionService:
    def __init__(
        self,
        *,
        worker_execution: WorkerExecutionService | None = None,
        extract_apex_domain_fn: Callable[[str], str] = extract_apex_domain,
        load_script_module_fn: Callable[[str], Any] = load_script_module,
        get_script_root_fn: Callable[[], Path] = get_script_root,
        settings_provider: Callable[[], Any] = get_settings,
        worker_execution_factory: Callable[[], WorkerExecutionService] = WorkerExecutionService,
        production_review_runner: Callable[[Session, Any], Any] | None = None,
        artifact_storage_factory: Callable[[], Any] = build_artifact_storage,
    ) -> None:
        self.worker_execution = worker_execution
        self._extract_apex_domain = extract_apex_domain_fn
        self._load_script_module = load_script_module_fn
        self._get_script_root = get_script_root_fn
        self._settings_provider = settings_provider
        self._worker_execution_factory = worker_execution_factory
        self._production_review_runner = production_review_runner
        self._artifact_storage_factory = artifact_storage_factory

    def execute_url(
        self,
        db: Session,
        url: str,
        *,
        url_id: int | None = None,
        discover: bool | None = None,
        **capture_kwargs: object,
    ) -> ScriptExecutionResult | TrialBlockedResult | TrialCapturedResult:
        if url_id is not None:
            self._verify_frontier_url_identity(db, url=url, url_id=url_id)
        apex = self._extract_apex_domain(url)
        apex_row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        if apex_row is not None:
            site_ai = self._site_ai_execution()
            execution_kwargs = dict(capture_kwargs)
            if discover is not None:
                execution_kwargs["discover"] = bool(discover)
            site_ai_result = site_ai.execute_controlled_apex(
                db,
                apex=apex_row,
                url=url,
                **execution_kwargs,
            )
            if site_ai_result is not None:
                return site_ai_result
            site_ai_package_result = site_ai.try_execute_route_script(
                db,
                apex=apex_row,
                url=url,
                **execution_kwargs,
            )
            if site_ai_package_result is not None:
                return site_ai_package_result
        route_script_id = route_script_id_for_apex(apex_row) if apex_row is not None else DEFAULT_ROUTE_SCRIPT_ID
        route_kwargs = dict(capture_kwargs)
        if discover is not None:
            route_kwargs["discover"] = bool(discover)
        return self.execute_route_folder(
            db,
            url=url,
            route_script_id=route_script_id,
            **route_kwargs,
        )

    @staticmethod
    def _verify_frontier_url_identity(db: Session, *, url: str, url_id: int) -> None:
        """Frontier rows are GET-only; the caller's URL must match the row."""

        frontier_url = (
            db.query(GetUrl)
            .filter(GetUrl.id == url_id, GetUrl.is_deleted.is_(False))
            .one_or_none()
        )
        if frontier_url is None:
            raise ScriptNotFoundError(f"Frontier URL not found: {url_id}")
        if persisted_url_identity(url) != persisted_url_identity(frontier_url.original_url):
            raise ValueError("requested URL conflicts with persisted frontier URL")

    def _site_ai_execution(self) -> SiteAiExecutionService:
        return SiteAiExecutionService(
            load_script_module_fn=self._load_script_module,
            execute_with_script=self.execute_with_script,
            production_review_runner=self._production_review_runner,
            artifact_storage_factory=self._artifact_storage_factory,
        )

    def execute_route_folder(
        self,
        db: Session,
        *,
        url: str,
        route_script_id: int,
        discover: bool | None = None,
        **capture_kwargs: object,
    ) -> ScriptExecutionResult:
        routed = self._route_resolver().resolve(db, url, route_script_id=route_script_id)
        execution_kwargs = dict(capture_kwargs)
        if discover is not None:
            execution_kwargs["discover"] = bool(discover)
        return self.execute_with_script(
            db,
            url=url,
            script_id=routed.script_id,
            script_path=str(routed.script_path),
            **execution_kwargs,
        )

    def _registered_routed_script(
        self,
        db: Session,
        *,
        url: str,
        route_script_id: int,
    ) -> tuple[CrawlerScript, Path]:
        routed = self._route_resolver().resolve(db, url, route_script_id=route_script_id)
        script = db.query(CrawlerScript).filter(CrawlerScript.id == routed.script_id).one()
        return script, routed.script_path

    def _routed_script_path(self, route_script_id: int, url: str) -> Path:
        return self._route_resolver().resolve_path(url, route_script_id)

    def _route_resolver(self) -> RouteResolver:
        return RouteResolver(
            self._get_script_root(),
            module_loader=self._load_script_module,
            default_script_registrar=ensure_default_route_script_registration,
        )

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
        discover: bool | None = None,
        **capture_kwargs: object,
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
                discover=True if discover is None else bool(discover),
                extra=capture_kwargs,
            )
        module = self._load_script_module(script_path)
        runtime = self._runtime(
            db,
            script_id=script_id,
            script_path=script_path,
            discovery_enabled=True if discover is None else bool(discover),
        )
        with bind_runtime(runtime):
            returned = module.capture_url(script_id=script_id, url=url, **capture_kwargs)
            if runtime.url_pool.flush(db):
                db.commit()
        # The capture outcome comes from the platform's own channel — the
        # RecordedCapture the store primitive left on the runtime. The
        # script's return value stays free-form (script-to-script data);
        # legacy dict returns are read as a fallback so externally authored
        # modules that never call the store primitive keep working.
        recorded = runtime.primary_capture()
        if recorded is not None:
            capture_kind: str | None = recorded.kind
            capture_id: int | None = recorded.id
            evidence = recorded.result
        elif isinstance(returned, RecordedCapture):
            # A routed child may be the script's intentional return value.
            # Keep child frames isolated in the runtime sink, but still honor
            # this explicit result at the application boundary.
            capture_kind = returned.kind
            capture_id = returned.id
            evidence = dict(returned.result)
        elif isinstance(returned, dict) and returned.get("capture_id") is not None:
            capture_kind = str(returned.get("capture_kind") or "get")
            capture_id = int(returned["capture_id"])  # legacy module contract
            evidence = returned
        else:
            capture_kind = None
            capture_id = None
            evidence = {}
        return ScriptExecutionResult(
            script_path=module.__file__ or "",
            capture_id=capture_id,
            capture_kind=capture_kind,
            script_id=script_id,
            result=evidence,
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
        discover: bool,
        extra: dict[str, object] | None = None,
    ) -> ScriptExecutionResult:
        request = CaptureRequest(
            url=url,
            script_id=script_id,
            discover=bool(discover),
            extra=dict(extra or {}),
        )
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
        return ScriptExecutionResult(
            script_path=script_path,
            capture_id=int(capture_id) if capture_id is not None else None,
            capture_kind=str(capture_kind) if capture_kind else None,
            script_id=script_id,
            result=result,
            is_trial=is_trial,
            trial_run_id=trial_run_id,
            worker_logs=list(worker_result.logs),
        )

    def render_capture(self, db: Session, *, capture_kind: str, capture_id: int) -> str:
        normalized_kind = str(capture_kind).strip().lower()
        if normalized_kind not in {"get", "post"}:
            raise ScriptNotFoundError(f"Unsupported capture kind: {capture_kind}")
        if normalized_kind == "get":
            capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
        else:
            capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
        if capture is None:
            raise ScriptNotFoundError(f"Capture not found: {normalized_kind}:{capture_id}")
        script = db.query(CrawlerScript).filter(CrawlerScript.id == capture.script_id).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not found for capture: {normalized_kind}:{capture_id}")
        module = self._load_script_module(script.script_path)
        render_capture = getattr(module, "render_capture", None)
        runtime = self._runtime(db, script_id=int(script.id), script_path=script.script_path)
        with bind_runtime(runtime):
            if callable(render_capture):
                return render_capture(normalized_kind, capture_id)
            if normalized_kind == "post":
                raise ScriptNotFoundError(
                    f"Script does not expose kind-aware render_capture for POST: {script.script_path}"
                )
            render_view = getattr(module, "render_view", None)
            if not callable(render_view):
                raise ScriptNotFoundError(f"Script does not expose a GET render hook: {script.script_path}")
            return render_view(capture_id)

    def render(self, db: Session, *, url: str) -> RenderResult:
        """Permissive per-URL render (primary interface)."""
        package = approved_package_for_url(db, url, extract_apex_domain_fn=self._extract_apex_domain)
        if package is not None:
            return render_site_ai_package(db, package=package, url=url)
        return self._render_no_script(db, url=url)

    def render_site_ai_url(self, db: Session, *, url: str) -> RenderResult:
        return render_site_ai_url_via_package(db, url=url, extract_apex_domain_fn=self._extract_apex_domain)

    def render_routed_resource(self, db: Session, *, url: str) -> ResourceResponse:
        routed = self._route_resolver().resolve(db, url)
        render = getattr(routed.module, "render_url", None)
        if not callable(render):
            raise ScriptNotFoundError("routed script must define render_url")
        runtime = self._runtime(
            db,
            script_id=routed.script_id,
            script_path=str(routed.script_path),
        )
        with bind_runtime(runtime):
            return ResourceResponse.coerce(_call_render(render, url, db=db, stage="production"))

    def _render_no_script(self, db: Session, *, url: str) -> RenderResult:
        apex = self._extract_apex_domain(url)
        apex_row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        route_script_id = route_script_id_for_apex(apex_row) if apex_row is not None else DEFAULT_ROUTE_SCRIPT_ID
        routed = self._route_resolver().resolve(db, url, route_script_id=route_script_id)
        module = routed.module
        render_fn = getattr(module, "render", None) or getattr(module, "render_url", None)
        if not callable(render_fn):
            raise ScriptNotFoundError("routed script must define render or render_url")
        runtime = self._runtime(
            db,
            script_id=routed.script_id,
            script_path=str(routed.script_path),
        )
        with bind_runtime(runtime):
            result = _call_render(
                render_fn,
                url,
                db=db if isinstance(db, Session) else None,
                stage=render_stage_for_no_script(),
            )
        return result if isinstance(result, RenderResult) else RenderResult.model_validate(result)

    def _runtime(
        self,
        db: Session,
        *,
        script_id: int,
        script_path: str,
        discovery_enabled: bool = True,
    ) -> ScriptRuntime:
        return ScriptRuntime(
            db=db,
            script_id=script_id,
            script_path=script_path,
            scripts_root=self._get_script_root(),
            route_resolver=self._route_resolver(),
            discovery_enabled=bool(discovery_enabled),
        )


def _call_render(fn: Any, url: str, *, db: Session | None, stage: str) -> Any:
    kwargs: dict[str, object] = {}
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        parameters = {}
    if db is not None and "db" in parameters:
        kwargs["db"] = db
    if "stage" in parameters:
        kwargs["stage"] = stage
    return fn(url, **kwargs)
