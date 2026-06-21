from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, Artifact, CrawlerScript, GetCapture, PostCapture, SiteAiPackage
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.script_runtime.loader import ScriptNotFoundError, get_script_root, load_script_module
from webarchiver.settings import get_settings
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.site_ai.package_runtime import (
    package_dir_from_script_path,
    render_url as render_site_package_url,
)
from webarchiver.site_ai.routing import route_script_id_for_apex
from webarchiver.site_ai.contracts import PRODUCTION_PACKAGE_STATUSES, RenderResult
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
    assert_route_resolved,
    assert_artifact_refs,
    assert_render_contains_record,
)
from webarchiver.site_ai.site_packages import load_template_contract
from webarchiver.site_ai.production_review import run_due_production_review
from webarchiver.storage.factory import build_artifact_storage
from webarchiver.route_packages.trial_staging import RoutePackageTrialStaging
from webarchiver.worker.contracts import CaptureRequest
from webarchiver.worker.service import WorkerExecutionService


def _resolve_routed_script_path(package_root: Path, script_path: object) -> Path:
    raw = Path(str(script_path)).expanduser()
    return raw.resolve(strict=False) if raw.is_absolute() else (package_root / raw).resolve(strict=False)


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


def _codec_quality(payload: dict[str, object]) -> dict[str, object]:
    quality = payload.get("quality") if isinstance(payload.get("quality"), dict) else {}
    residual_breakdown = payload.get("residual_breakdown") if isinstance(payload.get("residual_breakdown"), dict) else {}
    return {**quality, **residual_breakdown}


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
        production_review_runner: Callable[[Session, SiteAiPackage], Any] | None = None,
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
            site_ai_result = self._execute_site_ai_controlled_apex(db, apex=apex_row, url=url)
            if site_ai_result is not None:
                return site_ai_result
            route_script_id = route_script_id_for_apex(apex_row)
            if route_script_id:
                script = db.query(CrawlerScript).filter(CrawlerScript.id == route_script_id).one_or_none()
                if script is None:
                    raise ScriptNotFoundError(f"Apex route script not registered: {route_script_id}")
                package = package_for_script(db, script.id) if isinstance(db, Session) else None
                if package is not None and package.status in PRODUCTION_PACKAGE_STATUSES:
                    return self._execute_site_ai_package(db, url=url, package=package, stage=PRODUCTION_STAGE)
                return self.execute_with_script(db, url=url, script_id=script.id)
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
        trial = current_trial_run(db, package) if stage == STAGING_STAGE else None
        try:
            selection = self._route_site_ai_package_script(db, package=package, url=url)
            script = selection.script
            contract = load_template_contract(Path(package.package_path), script_path=script.script_path)
            trial_context = (
                self._site_ai_trial_context(db, package=package, trial=trial)
                if stage == STAGING_STAGE and trial is not None
                else nullcontext()
            )
            with trial_context:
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
                script_path=script.script_path,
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

    def _site_ai_trial_context(self, db: Session, *, package: SiteAiPackage, trial: Any):
        bind = db.get_bind()
        if bind is None or bind.dialect.name != "postgresql":
            return nullcontext()
        staging = RoutePackageTrialStaging()
        schema = staging.schema_name(package.id, trial.id)
        staging.create_trial_schema(db, schema)
        return staging.execution_context(db, schema)

    def _route_site_ai_package_script(self, db: Session, *, package: SiteAiPackage, url: str) -> SiteAiRouteSelection:
        router_path = str(Path(package.package_path) / "router.py")
        router_mod = self._load_script_module(router_path)
        route_url = getattr(router_mod, "route_url", None)
        if not callable(route_url):
            raise ScriptNotFoundError("site AI package router.py must define route_url")
        script_path = route_url(url)
        assert_route_resolved(url, script_path)  # the router owns routing; empty -> UnknownRoute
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
        script_path: str,
    ) -> list[dict[str, Any]]:
        payload = dict(result.result or {})
        assert_html = payload.pop("_site_ai_assert_html", None)
        codec_assert = payload.pop("_site_ai_codec_assert", None)
        storage_kind = str(payload.pop("_site_ai_storage_kind", "capture_artifact") or "capture_artifact")
        result.result = payload
        platform_codec_assert = self._assert_codec_capture(
            db,
            url=url,
            package=package,
            result=result,
            script_path=script_path,
            stage=stage,
            fallback_payload=codec_assert if isinstance(codec_assert, dict) else None,
            fallback_html=assert_html if isinstance(assert_html, str) else None,
        )
        codec_assert = platform_codec_assert or codec_assert
        if storage_kind != "capture_artifact":
            # The script persisted its own useful data (custom_table / artifact_only),
            # so there are no platform record_view rows to assert or store. The routed
            # codec has still been executed above; render then proves the script's own
            # store can serve the URL.
            render_site_package_url(package.package_path, url, db=db, stage=stage)
            return []
        records = record_views_from_result(payload, url=url)
        if isinstance(codec_assert, dict):
            records = self._records_with_codec_extraction(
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
            self._assert_codec_result(codec_assert, url=url, package=package)
        codec_quality = _codec_quality(codec_assert) if isinstance(codec_assert, dict) else None
        for record in records:
            if codec_quality:
                record["_codec_quality"] = codec_quality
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

    def _records_with_codec_extraction(
        self,
        records: list[dict[str, Any]],
        codec_assert: dict[str, object],
        *,
        payload: dict[str, object],
        url: str,
        script_id: int,
    ) -> list[dict[str, Any]]:
        extracted = codec_assert.get("extracted")
        if not isinstance(extracted, dict) or not extracted:
            return records
        if len(records) > 1:
            raise SiteAiAssertionError(
                "site AI codec extracted one record but script produced multiple record_view rows",
                failure_kind="record_assert_fail",
                evidence={
                    "url": url,
                    "status": "codec_record_cardinality_mismatch",
                    "script_record_count": len(records),
                    "codec_record_count": 1,
                },
            )
        out = records or [{"source_url": url}]
        artifact_id = _artifact_id_from_ref(payload.get("artifact_id"))
        for record in out:
            record.setdefault("source_url", url)
            if artifact_id is not None:
                record.setdefault("artifact_refs", {
                    "useful_payload": {
                        "artifact_id": artifact_id,
                        "script_id": script_id,
                        "kind": "site_ai_useful_artifact",
                    }
                })
            for field, value in extracted.items():
                if value is not None and value != "":
                    record[field] = value
        return out

    def _assert_codec_capture(
        self,
        db: Session,
        *,
        url: str,
        package: SiteAiPackage,
        result: ScriptExecutionResult,
        script_path: str,
        stage: str,
        fallback_payload: dict[str, object] | None = None,
        fallback_html: str | None = None,
    ) -> dict[str, object] | None:
        if not isinstance(db, Session):
            if fallback_payload is not None:
                return fallback_payload
            if fallback_html and fallback_html.strip():
                self._assert_codec_structure(package, fallback_html, url=url, script_path=script_path)
            return None
        html = self._capture_html_for_codec(db, result=result, url=url, package=package, required=True)
        if html is None:
            if fallback_html and fallback_html.strip():
                self._assert_codec_structure(package, fallback_html, url=url, script_path=script_path)
            return fallback_payload
        from webarchiver.site_ai.site_packages import load_codec
        from webarchiver.site_ai.template_tree import assert_extract

        payload = assert_extract(load_codec(Path(package.package_path), script_path=script_path), html).to_json()
        self._assert_codec_result(payload, url=url, package=package)
        return payload

    def _capture_html_for_codec(
        self,
        db: Session,
        *,
        result: ScriptExecutionResult,
        url: str,
        package: SiteAiPackage,
        required: bool = True,
    ) -> str | None:
        capture, artifact_id, content_type = self._capture_artifact_ref(db, capture_kind=result.capture_kind, capture_id=result.capture_id)
        _ = capture
        if artifact_id is None:
            if not required:
                return None
            raise SiteAiAssertionError(
                "site AI codec capture assertion requires a response artifact",
                failure_kind="structure_assert_fail",
                evidence={
                    "url": url,
                    "package_id": package.id,
                    "capture_kind": result.capture_kind,
                    "capture_id": result.capture_id,
                    "status": "codec_artifact_missing",
                },
            )
        artifact = db.query(Artifact).filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False)).one_or_none()
        if artifact is None:
            raise SiteAiAssertionError(
                "site AI codec capture artifact is missing",
                failure_kind="structure_assert_fail",
                evidence={
                    "url": url,
                    "package_id": package.id,
                    "artifact_id": artifact_id,
                    "status": "codec_artifact_missing",
                },
            )
        try:
            raw = self._artifact_storage_factory().get_bytes(artifact.storage_path)
        except FileNotFoundError as exc:
            raise SiteAiAssertionError(
                "site AI codec capture artifact bytes are missing",
                failure_kind="structure_assert_fail",
                evidence={
                    "url": url,
                    "package_id": package.id,
                    "artifact_id": artifact_id,
                    "storage_path": artifact.storage_path,
                    "status": "codec_artifact_missing",
                },
            ) from exc
        html, ok, error = _decode_with_charset_detection(raw, content_type=content_type or "text/html")
        if not ok or html is None:
            raise SiteAiAssertionError(
                "site AI codec capture artifact cannot be decoded",
                failure_kind="structure_assert_fail",
                evidence={
                    "url": url,
                    "package_id": package.id,
                    "artifact_id": artifact_id,
                    "decode_error": error,
                    "status": "codec_decode_failed",
                },
            )
        return html

    def _capture_artifact_ref(
        self,
        db: Session,
        *,
        capture_kind: str,
        capture_id: int,
    ) -> tuple[object | None, int | None, str | None]:
        if capture_kind == "get":
            capture = db.query(GetCapture).filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False)).one_or_none()
            return capture, getattr(capture, "artifact_id", None) if capture is not None else None, self._capture_content_type(db, capture)
        if capture_kind == "post":
            capture = db.query(PostCapture).filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False)).one_or_none()
            return capture, getattr(capture, "response_artifact_id", None) if capture is not None else None, self._capture_content_type(db, capture)
        return None, None, None

    def _capture_content_type(self, db: Session, capture: object | None) -> str | None:
        if capture is None:
            return None
        from webarchiver.db.models import ContentTypeCode

        code_id = getattr(capture, "content_type_code", None)
        if code_id is None:
            return None
        row = db.query(ContentTypeCode).filter(ContentTypeCode.id == code_id).one_or_none()
        value = getattr(row, "name", None) if row is not None else None
        return value.strip().lower() if isinstance(value, str) and value.strip() else None

    def _assert_codec_structure(self, package: SiteAiPackage, html: str, *, url: str, script_path: str | None = None) -> None:
        """D1: for codec packages the codec's own drift IS the structural assert.

        route_mismatch/drift → structure fail; extract_incomplete → record fail.
        """
        from webarchiver.site_ai.site_packages import load_codec
        from webarchiver.site_ai.template_tree import assert_extract

        result = assert_extract(load_codec(Path(package.package_path), script_path=script_path), html)
        diag = [d.to_json() for d in result.drift[:5]]
        evidence = {
            "url": url,
            "status": result.status,
            "drift": diag,
            "residual_breakdown": result.residual_breakdown,
            "quality": result.quality,
        }
        if result.status in ("route_mismatch", "drift"):
            raise SiteAiAssertionError(
                f"codec structural assert failed: {result.status}",
                failure_kind="structure_assert_fail",
                evidence=evidence,
            )
        if result.status == "extract_incomplete":
            raise SiteAiAssertionError(
                "codec extraction incomplete: a required value is missing",
                failure_kind="record_assert_fail",
                evidence=evidence,
            )

    def _assert_codec_result(self, payload: dict[str, object], *, url: str, package: SiteAiPackage) -> None:
        status = str(payload.get("status") or "")
        evidence = {
            "url": url,
            "package_id": package.id,
            "status": status,
            "drift": list(payload.get("drift") or [])[:5],
            "residual_breakdown": payload.get("residual_breakdown") or {},
            "quality": payload.get("quality") or {},
        }
        if status in ("route_mismatch", "drift"):
            raise SiteAiAssertionError(
                f"codec structural assert failed: {status}",
                failure_kind="structure_assert_fail",
                evidence=evidence,
            )
        if status == "extract_incomplete":
            raise SiteAiAssertionError(
                "codec extraction incomplete: a required value is missing",
                failure_kind="record_assert_fail",
                evidence=evidence,
            )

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
        if package is not None and package.status not in PRODUCTION_PACKAGE_STATUSES:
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
        if package is not None and package.status in PRODUCTION_PACKAGE_STATUSES:
            return package
        return None

    def _render_site_ai_package(self, db: Session, *, package: SiteAiPackage, url: str) -> RenderResult:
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
