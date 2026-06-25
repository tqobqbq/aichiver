from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, CrawlerScript, GetCapture, PostCapture
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.loader import ScriptNotFoundError, get_script_root, load_script_module
from webarchiver.settings import get_settings
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.site_ai.contracts import RenderResult
from webarchiver.site_ai.execution import (
    SiteAiExecutionService,
    approved_package_for_url,
    render_site_ai_package,
    render_stage_for_no_script,
    render_site_ai_url as render_site_ai_url_via_package,
)
from webarchiver.storage.factory import build_artifact_storage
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
    ) -> ScriptExecutionResult | TrialBlockedResult | TrialCapturedResult:
        apex = self._extract_apex_domain(url)
        apex_row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        if apex_row is not None:
            site_ai = self._site_ai_execution()
            site_ai_result = site_ai.execute_controlled_apex(db, apex=apex_row, url=url)
            if site_ai_result is not None:
                return site_ai_result
            site_ai_package_result = site_ai.try_execute_route_script(db, apex=apex_row, url=url)
            if site_ai_package_result is not None:
                return site_ai_package_result
            route_script_id = getattr(apex_row, "route_script_id", None)
            if route_script_id:
                script = db.query(CrawlerScript).filter(CrawlerScript.id == route_script_id).one_or_none()
                if script is None:
                    raise ScriptNotFoundError(f"Apex route script not registered: {route_script_id}")
                return self.execute_with_script(db, url=url, script_id=script.id)
        script_path = str(self._get_script_root() / "domain" / "requests_baseline.py")
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Baseline script not registered for path: {script_path}")
        return self.execute_with_script(db, url=url, script_id=script.id)

    def _site_ai_execution(self) -> SiteAiExecutionService:
        return SiteAiExecutionService(
            load_script_module_fn=self._load_script_module,
            execute_with_script=self.execute_with_script,
            production_review_runner=self._production_review_runner,
            artifact_storage_factory=self._artifact_storage_factory,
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
        package = approved_package_for_url(db, url, extract_apex_domain_fn=self._extract_apex_domain)
        if package is not None:
            return render_site_ai_package(db, package=package, url=url)
        return self._render_no_script(db, url=url)

    def render_site_ai_url(self, db: Session, *, url: str) -> RenderResult:
        return render_site_ai_url_via_package(db, url=url, extract_apex_domain_fn=self._extract_apex_domain)

    def _render_no_script(self, db: Session, *, url: str) -> RenderResult:
        baseline_path = str(self._get_script_root() / "domain" / "requests_baseline.py")
        module = self._load_script_module(baseline_path)
        render_fn = getattr(module, "render", None)
        if not callable(render_fn):
            raise ScriptNotFoundError("baseline script must define render")
        render_db = db if isinstance(db, Session) else None
        result = render_fn(url, db=render_db, stage=render_stage_for_no_script())
        return result if isinstance(result, RenderResult) else RenderResult.model_validate(result)
