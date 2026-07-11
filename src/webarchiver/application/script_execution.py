from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.db.bootstrap import ensure_default_route_script_registration
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ContentTypeCode,
    CrawlerScript,
    GetCapture,
    PostCapture,
    RequestBody,
    RequestMethodCode,
    Url,
)
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.loader import ScriptNotFoundError, get_script_root, load_script_module
from webarchiver.settings import get_settings
from webarchiver.request_replay import (
    idempotency_key_from_headers,
    merge_idempotency_key_header,
    normalize_idempotency_key,
)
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
from webarchiver.site_ai.routing import DEFAULT_ROUTE_SCRIPT_ID, normalize_route_script_id, route_script_id_for_apex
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
        **capture_kwargs: object,
    ) -> ScriptExecutionResult | TrialBlockedResult | TrialCapturedResult:
        if url_id is not None:
            capture_kwargs = self._restore_frontier_request_identity(
                db,
                url=url,
                url_id=url_id,
                capture_kwargs=capture_kwargs,
            )
        apex = self._extract_apex_domain(url)
        apex_row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        if apex_row is not None:
            site_ai = self._site_ai_execution()
            site_ai_result = site_ai.execute_controlled_apex(
                db,
                apex=apex_row,
                url=url,
                **capture_kwargs,
            )
            if site_ai_result is not None:
                return site_ai_result
            site_ai_package_result = site_ai.try_execute_route_script(db, apex=apex_row, url=url, **capture_kwargs)
            if site_ai_package_result is not None:
                return site_ai_package_result
        route_script_id = route_script_id_for_apex(apex_row) if apex_row is not None else DEFAULT_ROUTE_SCRIPT_ID
        return self.execute_route_folder(db, url=url, route_script_id=route_script_id, **capture_kwargs)

    def _restore_frontier_request_identity(
        self,
        db: Session,
        *,
        url: str,
        url_id: int,
        capture_kwargs: dict[str, object],
    ) -> dict[str, object]:
        frontier_url = (
            db.query(Url)
            .filter(Url.id == url_id, Url.is_deleted.is_(False))
            .one_or_none()
        )
        if frontier_url is None:
            raise ScriptNotFoundError(f"Frontier URL not found: {url_id}")
        if persisted_url_identity(url) != persisted_url_identity(
            frontier_url.original_url
        ):
            raise ValueError("requested URL conflicts with persisted frontier URL")
        method = db.get(RequestMethodCode, frontier_url.method_code)
        if method is None or method.name not in {"get", "post"}:
            raise ScriptNotFoundError(f"Unsupported request method for frontier URL: {url_id}")

        restored: dict[str, object] = {"request_method": method.name}
        persisted_retry_safe = bool(
            getattr(frontier_url, "request_retry_safe", False)
        )
        persisted_idempotency_key = normalize_idempotency_key(
            getattr(frontier_url, "idempotency_key", None)
        )
        if method.name == "get":
            if frontier_url.request_body_id is not None:
                raise ScriptNotFoundError(f"GET frontier URL has a request body: {url_id}")
            if persisted_retry_safe or persisted_idempotency_key is not None:
                raise ScriptNotFoundError(
                    f"GET frontier URL has a replay policy: {url_id}"
                )
        else:
            if frontier_url.request_body_id is None:
                raise ScriptNotFoundError(f"POST frontier URL has no request body: {url_id}")
            if persisted_idempotency_key is not None and not persisted_retry_safe:
                raise ScriptNotFoundError(
                    f"POST frontier URL key is not retry-safe: {url_id}"
                )
            request_body = db.get(RequestBody, frontier_url.request_body_id)
            if request_body is None:
                raise ScriptNotFoundError(f"Request body not found for frontier URL: {url_id}")
            artifact = (
                db.query(Artifact)
                .filter(
                    Artifact.id == request_body.artifact_id,
                    Artifact.is_deleted.is_(False),
                )
                .one_or_none()
            )
            content_type = db.get(ContentTypeCode, request_body.request_content_type_code)
            if artifact is None or content_type is None:
                raise ScriptNotFoundError(f"Request body dependencies missing for frontier URL: {url_id}")
            restored.update(
                request_body=self._artifact_storage_factory().get_bytes(artifact.storage_path),
                request_content_type=content_type.name,
            )
            if persisted_retry_safe:
                restored["retry_safe"] = True
            if persisted_idempotency_key is not None:
                restored["idempotency_key"] = persisted_idempotency_key

        merged = dict(capture_kwargs)
        provided_key = normalize_idempotency_key(merged.get("idempotency_key"))
        provided_header_key = idempotency_key_from_headers(
            merged.get("headers")
        )
        for candidate in (provided_key, provided_header_key):
            if candidate is not None and candidate != persisted_idempotency_key:
                raise ValueError(
                    "Idempotency-Key conflicts with persisted frontier request identity"
                )
        if persisted_idempotency_key is not None:
            merged["headers"] = merge_idempotency_key_header(
                merged.get("headers"),
                persisted_idempotency_key,
            )

        for key, value in restored.items():
            if key in merged and merged[key] is not None:
                if _normalized_request_value(key, merged[key]) != _normalized_request_value(key, value):
                    raise ValueError(f"{key} conflicts with persisted frontier request identity")
            merged[key] = value
        return merged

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
        **capture_kwargs: object,
    ) -> ScriptExecutionResult:
        script, routed_path = self._registered_routed_script(
            db,
            url=url,
            route_script_id=route_script_id,
        )
        return self.execute_with_script(
            db,
            url=url,
            script_id=int(script.id),
            script_path=str(routed_path),
            **capture_kwargs,
        )

    def _registered_routed_script(
        self,
        db: Session,
        *,
        url: str,
        route_script_id: int,
    ) -> tuple[CrawlerScript, Path]:
        routed_path = self._routed_script_path(route_script_id, url)
        script = db.query(CrawlerScript).filter(CrawlerScript.script_path == str(routed_path)).one_or_none()
        canonical_default_path = (
            self._get_script_root() / "site_packages" / str(DEFAULT_ROUTE_SCRIPT_ID) / "0.py"
        ).resolve(strict=False)
        if (
            script is None
            and normalize_route_script_id(route_script_id) == DEFAULT_ROUTE_SCRIPT_ID
            and routed_path == canonical_default_path
        ):
            script = ensure_default_route_script_registration(db, self._get_script_root())
        if script is None:
            raise ScriptNotFoundError(f"Script not registered for routed path: {routed_path}")
        return script, routed_path

    def _routed_script_path(self, route_script_id: int, url: str) -> Path:
        package_root = (self._get_script_root() / "site_packages" / str(normalize_route_script_id(route_script_id))).resolve(strict=False)
        router_path = package_root / "router.py"
        router = self._load_script_module(str(router_path))
        route_url = getattr(router, "route_url", None)
        if not callable(route_url):
            raise ScriptNotFoundError(f"Route folder {route_script_id} router.py must define route_url")
        selected = route_url(url)
        if not isinstance(selected, str) or not selected.strip():
            raise ScriptNotFoundError(f"Route folder {route_script_id} did not select a script")
        raw = Path(selected).expanduser()
        routed_path = raw.resolve(strict=False) if raw.is_absolute() else (package_root / raw).resolve(strict=False)
        try:
            routed_path.relative_to(package_root)
        except ValueError as exc:
            raise ScriptNotFoundError("Route folder selected script outside package") from exc
        if routed_path.suffix != ".py":
            raise ScriptNotFoundError("Route folder selected non-Python script")
        return routed_path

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
                extra=capture_kwargs,
            )
        module = self._load_script_module(script_path)
        result = module.capture_url(script_id=script_id, url=url, **capture_kwargs)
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
        extra: dict[str, object] | None = None,
    ) -> ScriptExecutionResult:
        request = CaptureRequest(url=url, script_id=script_id, extra=dict(extra or {}))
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

    def _render_no_script(self, db: Session, *, url: str) -> RenderResult:
        apex = self._extract_apex_domain(url)
        apex_row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex).one_or_none()
        route_script_id = route_script_id_for_apex(apex_row) if apex_row is not None else DEFAULT_ROUTE_SCRIPT_ID
        _script, routed_path = self._registered_routed_script(
            db,
            url=url,
            route_script_id=route_script_id,
        )
        module = self._load_script_module(str(routed_path))
        render_fn = getattr(module, "render", None) or getattr(module, "render_url", None)
        if not callable(render_fn):
            raise ScriptNotFoundError("routed script must define render or render_url")
        result = _call_render(render_fn, url, db=db if isinstance(db, Session) else None, stage=render_stage_for_no_script())
        return result if isinstance(result, RenderResult) else RenderResult.model_validate(result)


def _normalized_request_value(key: str, value: object) -> object:
    if key in {"request_method", "request_content_type"}:
        return str(value).strip().lower()
    if key == "request_body":
        if isinstance(value, str):
            return value.encode("utf-8")
        if isinstance(value, bytearray):
            return bytes(value)
    return value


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
