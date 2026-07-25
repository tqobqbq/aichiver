from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from webarchiver.db.bootstrap import ensure_default_route_script_registration
from webarchiver.db.models import (
    ApexDomain,
    ContentTypeCode,
    CrawlerScript,
    GetCapture,
    GetUrl,
    PostCapture,
    RequestBody,
)
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.replay.urlkey_index import (
    ReplayCaptureIdentityMismatchError,
    ReplayUrlkeyIndexPersistenceError,
    replay_urlkey_capture_index_is_persisted,
)
from webarchiver.script_runtime.binding import (
    PLATFORM_STORE_RECEIPT,
    CaptureRecordWriter,
    NestedCaptureRecordError,
    ScriptRecordPersistenceError,
    ScriptRuntime,
    bind_runtime,
    capture_settlement_receipt,
    commit_runtime_unit_of_work,
    normalize_capture_id,
)
from webarchiver.script_runtime.contracts import ResourceResponse
from webarchiver.script_runtime.loader import ScriptNotFoundError, get_script_root, load_script_module
from webarchiver.script_runtime.result_envelope import project_capture_result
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
from webarchiver.site_ai.production_review import ProductionReviewRunner
from webarchiver.site_ai.routing import DEFAULT_ROUTE_SCRIPT_ID, route_script_id_for_apex
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.storage.shared import persisted_url_identity
from webarchiver.worker.contracts import CaptureRequest
from webarchiver.worker.service import WorkerExecutionService


_WORKER_CAPTURE_SCHEMA_VERSION = 1
_WORKER_CAPTURE_IDENTITY_ERROR_PREFIX = "capture_identity_mismatch:"
_WORKER_CAPTURE_PERSISTENCE_ERROR_PREFIX = "replay_persistence_failed:"


def _capture_outcome_from_runtime(
    db: Session,
    runtime: ScriptRuntime,
    *,
    expected_url: str,
) -> tuple[
    str | None,
    int | None,
    dict[str, object],
]:
    """Read and verify only the platform runtime capture channel."""

    recorded = runtime.primary_capture()
    if recorded is None:
        return None, None, {}
    if recorded.persistence_receipt != PLATFORM_STORE_RECEIPT:
        raise ReplayUrlkeyIndexPersistenceError(
            "runtime capture is missing its platform store receipt"
        )
    capture_kind = recorded.kind
    capture_id = normalize_capture_id(recorded.id)
    if (
        not isinstance(capture_kind, str)
        or capture_kind not in {"get", "post"}
        or capture_id is None
    ):
        raise ReplayCaptureIdentityMismatchError(
            "runtime capture returned an invalid capture identity"
        )

    is_platform_store = runtime.persistence_uow.contains_platform_store(
        capture_kind,
        capture_id,
    )
    try:
        is_persisted = replay_urlkey_capture_index_is_persisted(
            db,
            capture_kind=capture_kind,
            capture_id=capture_id,
            expected_url=expected_url,
            lock_for_settlement=not is_platform_store,
        )
    except ReplayCaptureIdentityMismatchError:
        raise
    except ReplayUrlkeyIndexPersistenceError:
        raise
    except SQLAlchemyError as exc:
        raise ReplayUrlkeyIndexPersistenceError(
            "runtime capture persistence verification failed"
        ) from exc
    if not is_persisted:
        persistence_mode = "store" if is_platform_store else "reuse"
        raise ReplayUrlkeyIndexPersistenceError(
            f"runtime {persistence_mode} capture is missing its Capture+Replay proof: "
            f"{capture_kind}:{capture_id}"
        )
    evidence = dict(recorded.result) if isinstance(recorded.result, dict) else {}
    evidence["reused"] = not is_platform_store
    return capture_kind, capture_id, evidence


def _decode_worker_capture_envelope(
    payload: object,
) -> tuple[str | None, int | None, dict[str, object]]:
    """Decode the only supported worker capture protocol version."""

    if not isinstance(payload, dict) or set(payload) != {"schema_version", "capture"}:
        raise RuntimeError("capture worker returned an invalid protocol envelope")
    schema_version = payload.get("schema_version")
    if (
        not isinstance(schema_version, int)
        or isinstance(schema_version, bool)
        or schema_version != _WORKER_CAPTURE_SCHEMA_VERSION
    ):
        raise RuntimeError("capture worker returned an unsupported schema_version")
    capture = payload.get("capture")
    if capture is None:
        return None, None, {}
    if not isinstance(capture, dict) or set(capture) != {"kind", "id", "evidence"}:
        raise RuntimeError("capture worker returned an invalid capture envelope")
    capture_kind = capture.get("kind")
    capture_id = normalize_capture_id(capture.get("id"))
    evidence = capture.get("evidence")
    if (
        not isinstance(capture_kind, str)
        or capture_kind not in {"get", "post"}
        or capture_id is None
    ):
        raise ReplayCaptureIdentityMismatchError(
            "capture worker returned an invalid capture identity"
        )
    if not isinstance(evidence, dict) or any(
        not isinstance(key, str) for key in evidence
    ):
        raise RuntimeError("capture worker returned invalid capture evidence")
    if {"capture_kind", "capture_id"}.intersection(evidence):
        raise RuntimeError("capture worker duplicated control identity in evidence")
    return capture_kind, capture_id, dict(evidence)


def _trusted_platform_capture_evidence(
    db: Session,
    evidence: dict[str, object],
    *,
    capture_kind: str | None,
    capture_id: int | None,
) -> dict[str, object]:
    """Overlay durable capture references and transport outcome from the DB."""

    if (
        not isinstance(db, Session)
        or capture_kind not in {"get", "post"}
        or not isinstance(capture_id, int)
        or isinstance(capture_id, bool)
        or capture_id <= 0
    ):
        return evidence
    capture_model = GetCapture if capture_kind == "get" else PostCapture
    capture = (
        db.query(capture_model)
        .filter(
            capture_model.id == capture_id,
            capture_model.is_deleted.is_(False),
        )
        .one_or_none()
    )
    if capture is None:
        raise ReplayCaptureIdentityMismatchError(
            f"platform capture is missing: {capture_kind}:{capture_id}"
        )

    projected_source = dict(evidence)
    for field in (
        "artifact_id",
        "response_artifact_id",
        "request_body_id",
        "request_artifact_id",
        "request_content_type_code",
        "url_id",
        "status_code",
        "http_status",
        "content_type",
    ):
        projected_source.pop(field, None)

    url_id = getattr(capture, "url_id", None)
    if isinstance(url_id, int) and not isinstance(url_id, bool) and url_id > 0:
        projected_source["url_id"] = url_id
    artifact_id = getattr(
        capture,
        "artifact_id" if capture_kind == "get" else "response_artifact_id",
        None,
    )
    if isinstance(artifact_id, int) and not isinstance(artifact_id, bool) and artifact_id > 0:
        projected_source["artifact_id"] = artifact_id
        if capture_kind == "post":
            projected_source["response_artifact_id"] = artifact_id

    if capture_kind == "post":
        request_body_id = getattr(capture, "request_body_id", None)
        if (
            isinstance(request_body_id, int)
            and not isinstance(request_body_id, bool)
            and request_body_id > 0
        ):
            projected_source["request_body_id"] = request_body_id
            request_body = db.get(RequestBody, request_body_id)
            if request_body is not None:
                request_artifact_id = getattr(request_body, "artifact_id", None)
                request_content_type_code = getattr(
                    request_body,
                    "request_content_type_code",
                    None,
                )
                if isinstance(request_artifact_id, int) and request_artifact_id > 0:
                    projected_source["request_artifact_id"] = request_artifact_id
                if (
                    isinstance(request_content_type_code, int)
                    and request_content_type_code > 0
                ):
                    projected_source["request_content_type_code"] = (
                        request_content_type_code
                    )

    http_status = getattr(capture, "http_status", None)
    if isinstance(http_status, int) and not isinstance(http_status, bool):
        projected_source["status_code"] = http_status
        projected_source["http_status"] = http_status
    content_type_code = getattr(capture, "content_type_code", None)
    if isinstance(content_type_code, int) and content_type_code > 0:
        content_type = db.get(ContentTypeCode, content_type_code)
        content_type_name = getattr(content_type, "name", None)
        if isinstance(content_type_name, str):
            projected_source["content_type"] = content_type_name

    raw_status = getattr(capture, "status", None)
    capture_status = str(getattr(raw_status, "value", raw_status) or "").strip().lower()
    authoritative_outcome = {
        "challenged": "challenge",
        "blocked": "blocked",
    }.get(capture_status)
    existing_escalation = projected_source.get("escalation")
    if authoritative_outcome is not None:
        escalation = (
            dict(existing_escalation)
            if isinstance(existing_escalation, dict)
            and existing_escalation.get("outcome") == authoritative_outcome
            else {}
        )
        escalation["outcome"] = authoritative_outcome
        projected_source["escalation"] = escalation
    elif isinstance(existing_escalation, dict) and existing_escalation.get(
        "outcome"
    ) in {"challenge", "blocked"}:
        projected_source.pop("escalation", None)
    return projected_source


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
        production_review_runner: ProductionReviewRunner | None = None,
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
        capture_record_writer: CaptureRecordWriter | None = None,
        **capture_kwargs: object,
    ) -> ScriptExecutionResult:
        if capture_record_writer is not None and not callable(capture_record_writer):
            raise TypeError("capture_record_writer must be callable")
        if script_path is None:
            script = db.query(CrawlerScript).filter(CrawlerScript.id == script_id).one_or_none()
            if script is None:
                raise ScriptNotFoundError(f"Unknown script id: {script_id}")
            script_path = script.script_path
        if use_worker:
            if capture_record_writer is not None:
                raise ValueError(
                    "worker capture cannot invoke an in-process record writer"
                )
            return self._execute_capture_with_worker(
                db,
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
            capture_record_writer=capture_record_writer,
        )
        root_settlement_started = False
        saved_record_count: int | None = None
        settlement_receipt = None
        try:
            with bind_runtime(runtime):
                # The return value is private script-to-script communication.
                # Only the platform runtime channel may describe a capture to
                # the application boundary.
                module.capture_url(script_id=script_id, url=url, **capture_kwargs)
                runtime.url_pool.flush(db)
                (
                    capture_kind,
                    capture_id,
                    evidence,
                ) = _capture_outcome_from_runtime(
                    db,
                    runtime,
                    expected_url=url,
                )
                evidence = _trusted_platform_capture_evidence(
                    db,
                    evidence,
                    capture_kind=capture_kind,
                    capture_id=capture_id,
                )
                record_receipt = runtime.capture_record_receipt
                if capture_record_writer is not None and record_receipt is None:
                    raise RuntimeError(
                        "record-producing execution did not call the runtime writer"
                    )
                saved_record_count = (
                    record_receipt.saved_record_count
                    if record_receipt is not None
                    else None
                )
                # Build the bounded envelope while rollback is still possible.
                # A projector failure must not turn a committed capture into
                # an externally reported worker/script error.
                evidence = project_capture_result(
                    evidence,
                    trusted_capture_kind=capture_kind,
                    trusted_capture_id=capture_id,
                    trusted_saved_record_count=saved_record_count,
                )
                matching_receipts = tuple(
                    receipt
                    for receipt in runtime.capture_settlement_receipts()
                    if receipt.capture.key == (capture_kind, capture_id)
                )
                if capture_kind is not None and capture_id is not None:
                    if len(matching_receipts) != 1:
                        raise ReplayUrlkeyIndexPersistenceError(
                            "primary capture is missing its store-time settlement receipt"
                        )
                    settlement_receipt = matching_receipts[0]
                # A successful root frame may have written through any script
                # primitive (Artifact/custom table/ORM), even when its primary
                # Capture is a durable reuse and neither the URL pool nor the
                # Capture ledger is pending.  Settle every successful root
                # execution so no auxiliary write can be reported as saved and
                # then be rolled back by a later session close/frontier flush.
                root_settlement_started = True
                try:
                    commit_runtime_unit_of_work(db, runtime)
                except (
                    NestedCaptureRecordError,
                    ReplayUrlkeyIndexPersistenceError,
                    ScriptRecordPersistenceError,
                ):
                    raise
                except Exception as exc:
                    raise ReplayUrlkeyIndexPersistenceError(
                        "script capture transaction failed"
                    ) from exc
        except BaseException as failure:
            # A later Frontier failure flush must never commit writes left by a
            # script that did not reach its own root settlement boundary.
            cleanup_failures: list[BaseException] = []
            if not root_settlement_started:
                try:
                    db.rollback()
                except BaseException as rollback_failure:
                    cleanup_failures.append(rollback_failure)
            clear_url_pool = getattr(runtime.url_pool, "clear", None)
            if callable(clear_url_pool):
                try:
                    clear_url_pool()
                except BaseException as clear_failure:
                    cleanup_failures.append(clear_failure)
            try:
                runtime.settle_root_transaction()
            except BaseException as settlement_failure:
                cleanup_failures.append(settlement_failure)
            if cleanup_failures:
                raise BaseExceptionGroup(
                    "script execution and transaction cleanup both failed",
                    [failure, *cleanup_failures],
                ) from None
            raise
        return ScriptExecutionResult(
            script_path=module.__file__ or "",
            capture_id=capture_id,
            capture_kind=capture_kind,
            script_id=script_id,
            result=evidence,
            is_trial=is_trial,
            trial_run_id=trial_run_id,
            saved_record_count=saved_record_count,
            settlement_receipt=settlement_receipt,
        )

    def _execute_capture_with_worker(
        self,
        db: Session,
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
            worker_error = str(worker_result.error or "")
            if worker_error.startswith(_WORKER_CAPTURE_IDENTITY_ERROR_PREFIX):
                raise ReplayCaptureIdentityMismatchError(
                    worker_error[len(_WORKER_CAPTURE_IDENTITY_ERROR_PREFIX) :]
                    or "capture worker returned an invalid capture identity"
                )
            if worker_error.startswith(_WORKER_CAPTURE_PERSISTENCE_ERROR_PREFIX):
                raise ReplayUrlkeyIndexPersistenceError(
                    worker_error[len(_WORKER_CAPTURE_PERSISTENCE_ERROR_PREFIX) :]
                    or "capture worker persistence failed"
                )
            raise RuntimeError("capture_worker_failed")
        capture_kind, capture_id, result = _decode_worker_capture_envelope(
            worker_result.payload
        )
        settlement_receipt = None
        if capture_kind is not None and capture_id is not None:
            try:
                is_persisted = replay_urlkey_capture_index_is_persisted(
                    db,
                    capture_kind=capture_kind,
                    capture_id=capture_id,
                    expected_url=url,
                )
            except ReplayCaptureIdentityMismatchError:
                raise
            except ReplayUrlkeyIndexPersistenceError:
                raise
            except SQLAlchemyError as exc:
                raise ReplayUrlkeyIndexPersistenceError(
                    "capture worker persistence verification failed"
                ) from exc
            if not is_persisted:
                raise ReplayUrlkeyIndexPersistenceError(
                    "capture worker returned a capture without durable Capture+Replay proof: "
                    f"{capture_kind}:{capture_id}"
                )
            if isinstance(db, Session):
                settlement_receipt = capture_settlement_receipt(
                    db,
                    capture_kind=capture_kind,
                    capture_id=capture_id,
                )
        result = _trusted_platform_capture_evidence(
            db,
            result,
            capture_kind=capture_kind,
            capture_id=capture_id,
        )
        result = project_capture_result(
            result,
            trusted_capture_kind=capture_kind,
            trusted_capture_id=capture_id,
            trusted_saved_record_count=None,
        )
        return ScriptExecutionResult(
            script_path=script_path,
            capture_id=capture_id,
            capture_kind=capture_kind,
            script_id=script_id,
            result=result,
            is_trial=is_trial,
            trial_run_id=trial_run_id,
            worker_logs=list(worker_result.logs),
            saved_record_count=None,
            settlement_receipt=settlement_receipt,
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
        capture_record_writer: CaptureRecordWriter | None = None,
    ) -> ScriptRuntime:
        return ScriptRuntime(
            db=db,
            script_id=script_id,
            script_path=script_path,
            scripts_root=self._get_script_root(),
            route_resolver=self._route_resolver(),
            discovery_enabled=bool(discovery_enabled),
            capture_record_writer=capture_record_writer,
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
