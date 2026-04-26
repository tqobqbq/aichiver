from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, CrawlerScript, GetCapture, PostCapture
from webarchiver.route_packages import _get_registry
from webarchiver.route_packages.service import RoutePackageService
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.routes.resolver import extract_apex_domain
from webarchiver.script_loader import SCRIPT_ROOT, ScriptNotFoundError, load_script_module, resolve_script_for_url


@dataclass(slots=True)
class ScriptExecutionResult:
    script_path: str
    capture_id: int
    capture_kind: str
    script_id: int
    result: dict | None = None
    is_trial: bool = False
    trial_run_id: int | None = None


@dataclass(slots=True)
class TrialBlockedResult:
    package_id: int
    trial_run_id: int
    blocked_url_id: int
    url: str
    reason: str = "trial_quota_exhausted"


class TrialClaimContractError(RuntimeError):
    pass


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


class ScriptExecutionService:
    def __init__(self) -> None:
        self.route_package_service = RoutePackageService()
        self.trial_staging = RoutePackageTrialStaging()

    def execute_url(self, db: Session, url: str, *, url_id: int | None = None) -> ScriptExecutionResult | TrialBlockedResult:
        apex = extract_apex_domain(url)
        apex_row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        if apex_row is not None:
            selection = _get_registry().resolve(apex_row.id)
            if selection is not None:
                claim = None
                if selection.status == "trial":
                    claim = self.route_package_service.claim_trial_execution(
                        db,
                        package_id=selection.package_id,
                        url=url,
                        url_id=url_id,
                    )
                    if not claim.allowed:
                        if claim.trial_run is None or claim.blocked_url is None:
                            raise TrialClaimContractError("Trial claim missing blocked execution metadata")
                        return TrialBlockedResult(
                            package_id=selection.package_id,
                            trial_run_id=claim.trial_run.id,
                            blocked_url_id=claim.blocked_url.id,
                            url=claim.blocked_url.url,
                        )
                    if claim.trial_run is None:
                        raise TrialClaimContractError("Trial claim missing trial run metadata")
                    try:
                        return self._execute_route_package_selection(
                            db,
                            url=url,
                            selection=selection,
                            is_trial=True,
                            trial_run_id=claim.trial_run.id,
                            trial_schema_name=claim.trial_run.schema_name,
                        )
                    except TrialClaimContractError:
                        raise
                    except Exception as exc:
                        raise TrialExecutionError(
                            package_id=selection.package_id,
                            trial_run_id=claim.trial_run.id,
                            url=url,
                            error_kind=type(exc).__name__,
                        ) from exc
                elif selection.status != "active":
                    raise ValueError(f"Unsupported route package selection status: {selection.status}")

                return self._execute_route_package_selection(db, url=url, selection=selection)
        # Legacy fallback
        module = resolve_script_for_url(url)
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == (module.__file__ or "")).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for path: {module.__file__}")
        return self.execute_with_script(db, url=url, script_id=script.id)

    def _execute_route_package_selection(
        self,
        db: Session,
        *,
        url: str,
        selection,
        is_trial: bool = False,
        trial_run_id: int | None = None,
        trial_schema_name: str | None = None,
    ) -> ScriptExecutionResult:
        router_path = str(SCRIPT_ROOT / str(selection.folder_id) / "router.py")
        router_mod = load_script_module(router_path)
        script_path = router_mod.route_url(url)
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == script_path).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for path: {script_path}")
        if is_trial:
            if trial_run_id is None or trial_schema_name is None:
                raise TrialClaimContractError("Trial claim missing trial run metadata")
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

    def execute_with_script(
        self,
        db: Session,
        *,
        url: str,
        script_id: int,
        script_path: str | None = None,
        is_trial: bool = False,
        trial_run_id: int | None = None,
    ) -> ScriptExecutionResult:
        if script_path is None:
            script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
            if script is None:
                raise ScriptNotFoundError(f"Unknown script id: {script_id}")
            script_path = script.script_path
        module = load_script_module(script_path)
        result = module.capture_url(workspace_id=0, script_id=script_id, url=url)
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

    def render_capture(self, db: Session, *, capture_kind: str, capture_id: int) -> str:
        if capture_kind == "get":
            capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
        else:
            capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
        if capture is None:
            raise ScriptNotFoundError(f"Capture not found: {capture_kind}:{capture_id}")
        script = db.query(CrawlerScript).filter(CrawlerScript.id == capture.script_id, CrawlerScript.is_active.is_(True)).one_or_none()
        if script is None:
            raise ScriptNotFoundError(f"Script not found for capture: {capture_kind}:{capture_id}")
        module = load_script_module(script.script_path)
        return module.render_view(capture_id)
