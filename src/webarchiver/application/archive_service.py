from __future__ import annotations

from pathlib import Path
from typing import AbstractSet, Any, Callable

from sqlalchemy.orm import Session

from webarchiver.application.failure_payloads import exception_error_kind, failure_payload
from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.script_execution import ScriptExecutionService
from webarchiver.application.script_execution_types import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.capture.proxy_context import use_capture_proxy
from webarchiver.db.bootstrap import (
    create_tables,
    ensure_codebooks,
    ensure_default_route_script_registration,
    ensure_seed_script_registration,
)
from webarchiver.db.models import Artifact, GetCapture, PostCapture
from webarchiver.extract.readable_text import READABLE_TEXT_EXTRACTION_DESCRIPTOR, readability_signal
from webarchiver.script_runtime.result_envelope import (
    project_auto_generation_result,
    project_capture_result,
    project_worker_logs,
)
from webarchiver.script_runtime.contracts import CaptureDeferred
from webarchiver.settings import get_settings
from webarchiver.site_ai.service import SiteAiCrawlerGenerationService
from webarchiver.storage.factory import build_artifact_storage


_READABILITY_PREVIEW_BYTES = 65536
SiteAiGenerationPolicy = Callable[[dict[str, object], str | None], bool]


def default_site_ai_generation_policy(payload: dict[str, object], url: str | None) -> bool:
    return True


def _capture_result_payload(
    url: str,
    result: ScriptExecutionResult,
) -> dict[str, object]:
    payload = {
        "url": url,
        "script_path": result.script_path,
        "script_id": result.script_id,
        "capture_id": result.capture_id,
        "capture_kind": result.capture_kind,
        "result": _public_script_result(
            result.result or {},
            capture_kind=result.capture_kind,
            capture_id=result.capture_id,
            saved_record_count=result.saved_record_count,
        ),
    }
    worker_logs = project_worker_logs(getattr(result, "worker_logs", None))
    if worker_logs:
        payload["worker_logs"] = worker_logs
    return payload


def _public_script_result(
    result: dict[str, object],
    *,
    capture_kind: str | None,
    capture_id: int | None,
    saved_record_count: int | None,
) -> dict[str, object]:
    projected = project_capture_result(
        result,
        trusted_capture_kind=capture_kind,
        trusted_capture_id=capture_id,
        trusted_saved_record_count=saved_record_count,
    )
    # Capture identity is already a typed top-level field in the Archive API.
    projected.pop("capture_kind", None)
    projected.pop("capture_id", None)
    return projected


class ArchiveService:
    def __init__(
        self,
        *,
        script_execution: ScriptExecutionService | None = None,
        frontier_runner: FrontierRunner | None = None,
        settings_provider: Callable[[], Any] = get_settings,
        create_tables_fn: Callable[[], None] = create_tables,
        ensure_codebooks_fn: Callable[[Session], None] = ensure_codebooks,
        ensure_seed_script_registration_fn: Callable[[Session, str], Any] = ensure_seed_script_registration,
        ensure_default_route_script_registration_fn: Callable[[Session, str | Path], Any] = ensure_default_route_script_registration,
        site_ai_generation: SiteAiCrawlerGenerationService | None = None,
        site_ai_generation_policy: SiteAiGenerationPolicy = default_site_ai_generation_policy,
    ) -> None:
        self.script_execution = script_execution or ScriptExecutionService()
        self.frontier_runner = frontier_runner or FrontierRunner()
        self._settings_provider = settings_provider
        self._create_tables = create_tables_fn
        self._ensure_codebooks = ensure_codebooks_fn
        self._ensure_seed_script_registration = ensure_seed_script_registration_fn
        self._ensure_default_route_script_registration = ensure_default_route_script_registration_fn
        self.site_ai_generation = site_ai_generation or SiteAiCrawlerGenerationService()
        self._site_ai_generation_policy = site_ai_generation_policy

    def bootstrap(self, db: Session) -> dict[str, int]:
        self._create_tables()
        self._ensure_codebooks(db)
        scripts_root = Path(self._settings_provider().scripts_root)
        self._ensure_default_route_script_registration(db, scripts_root)
        seed_paths = [
            str(scripts_root / "domain" / "example_com.py"),
            str(scripts_root / "domain" / "playwright_baseline.py"),
            str(scripts_root / "domain" / "post_baseline.py"),
        ]
        for script_path in seed_paths:
            self._ensure_seed_script_registration(db, script_path)
        return {"seed_script_count": len(seed_paths) + 1}

    def capture_url(
        self,
        db: Session,
        url: str,
        *,
        proxy_url: str | None = None,
        discover: bool | None = None,
        request_method: str | None = None,
        request_body: object | None = None,
        request_content_type: str | None = None,
    ) -> dict[str, object]:
        try:
            with use_capture_proxy(proxy_url):
                capture_extra: dict[str, object] = {}
                if request_method is not None:
                    capture_extra["request_method"] = request_method
                if request_body is not None:
                    capture_extra["request_body"] = request_body
                if request_content_type is not None:
                    capture_extra["request_content_type"] = request_content_type
                if discover is not None:
                    capture_extra["discover"] = bool(discover)
                result = self.script_execution.execute_url(db, url=url, **capture_extra)
        except TrialExecutionError as exc:
            return failure_payload(
                status="trial_failed",
                error_kind=exc.error_kind,
                reason=exc.reason,
                next_action="review_package",
                extras={
                    "url": url,
                    "package_id": exc.package_id,
                    "trial_run_id": exc.trial_run_id,
                },
            )
        except CaptureDeferred as exc:
            return failure_payload(
                status="capture_deferred",
                error_kind="capture_deferred",
                reason=exc.reason,
                next_action="retry_later",
                extras={
                    "url": url,
                    "not_before": (
                        exc.not_before.isoformat()
                        if exc.not_before is not None
                        else None
                    ),
                },
            )
        if isinstance(result, TrialBlockedResult):
            return failure_payload(
                status="blocked_trial_quota",
                error_kind="quota_exhausted",
                reason=result.reason,
                next_action="retry_later",
                extras={
                    "url": url,
                    "package_id": result.package_id,
                    "trial_run_id": result.trial_run_id,
                },
            )
        if isinstance(result, TrialCapturedResult):
            return {
                "url": url,
                "status": result.status,
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
            }
        payload = _capture_result_payload(url, result)
        self._attach_site_ai_generation(db, payload, url=url)
        return payload

    def capture_url_with_script(
        self,
        db: Session,
        *,
        url: str,
        script_id: int,
        use_worker: bool = False,
        include_readability_signal: bool = False,
        discover: bool | None = None,
    ) -> dict[str, object]:
        capture_kwargs: dict[str, object] = {}
        if discover is not None:
            capture_kwargs["discover"] = bool(discover)
        result = self.script_execution.execute_with_script(
            db,
            url=url,
            script_id=script_id,
            use_worker=use_worker,
            **capture_kwargs,
        )
        payload = _capture_result_payload(url, result)
        if include_readability_signal and isinstance(result.capture_id, int) and result.capture_kind:
            readable_text_extraction = _capture_readable_text_extraction(
                db,
                capture_kind=str(result.capture_kind),
                capture_id=result.capture_id,
            )
            if readable_text_extraction is not None:
                payload["readable_text_extraction"] = readable_text_extraction
        return payload

    def render_capture(self, db: Session, *, capture_kind: str, capture_id: int) -> str:
        return self.script_execution.render_capture(db, capture_kind=capture_kind, capture_id=capture_id)

    def render_site_ai_url(self, db: Session, *, url: str) -> dict[str, object]:
        result = self.script_execution.render_site_ai_url(db, url=url)
        return result.model_dump(mode="json", exclude_none=True)

    def render_routed_resource(self, db: Session, *, url: str):
        return self.script_execution.render_routed_resource(db, url=url)

    def run_next_frontier(
        self,
        db: Session,
        *,
        proxy_url: str | None = None,
        discover: bool | None = None,
        exclude_url_ids: AbstractSet[int] | None = None,
    ) -> dict[str, object] | None:
        runner_kwargs: dict[str, object] = {}
        if exclude_url_ids is not None:
            runner_kwargs["exclude_url_ids"] = exclude_url_ids
        if discover is not None:
            runner_kwargs["discover"] = bool(discover)
        with use_capture_proxy(proxy_url):
            result = self.frontier_runner.run_next(db, **runner_kwargs)
        if isinstance(result, dict):
            self._attach_site_ai_generation(db, result)
        return result

    def _attach_site_ai_generation(
        self,
        db: Session,
        payload: dict[str, object],
        *,
        url: str | None = None,
    ) -> None:
        if self.site_ai_generation is None:
            return
        try:
            if not self._site_ai_generation_policy(payload, url):
                return
            generation = self.site_ai_generation.maybe_generate_after_capture_result(db, payload, url=url)
        except Exception as exc:
            generation = failure_payload(
                status="failed",
                error_kind=exception_error_kind(exc),
                reason="site_ai_generation_failed",
                next_action="inspect_logs",
            )
        projected = project_auto_generation_result(generation)
        if projected and projected.get("status") != "not_eligible":
            payload["site_ai_generation"] = projected


def _capture_readable_text_extraction(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> dict[str, object] | None:
    artifact_id = _response_artifact_id(db, capture_kind=capture_kind, capture_id=capture_id)
    if artifact_id is None:
        return None
    artifact = (
        db.query(Artifact)
        .filter(Artifact.id == artifact_id, Artifact.is_deleted.is_(False))
        .one_or_none()
    )
    if artifact is None:
        return None
    storage = build_artifact_storage()
    try:
        read_prefix = getattr(storage, "get_bytes_prefix", None)
        if callable(read_prefix):
            raw = read_prefix(artifact.storage_path, _READABILITY_PREVIEW_BYTES)
        elif (
            isinstance(artifact.size_bytes, int)
            and not isinstance(artifact.size_bytes, bool)
            and 0 <= artifact.size_bytes <= _READABILITY_PREVIEW_BYTES
        ):
            raw = storage.get_bytes(artifact.storage_path)
        else:
            # Readability evidence is optional.  An unknown backend without a
            # bounded range primitive must not make the Archive mainline load
            # an arbitrarily large object merely to derive a small signal.
            return None
    except FileNotFoundError:
        return None
    preview = raw.decode("utf-8", errors="ignore")
    metadata: dict[str, object] = dict(READABLE_TEXT_EXTRACTION_DESCRIPTOR)
    metadata["readability_signal"] = readability_signal(preview)
    return metadata


def _response_artifact_id(
    db: Session,
    *,
    capture_kind: str,
    capture_id: int,
) -> int | None:
    if capture_kind == "get":
        capture = (
            db.query(GetCapture)
            .filter(GetCapture.id == capture_id, GetCapture.is_deleted.is_(False))
            .one_or_none()
        )
        artifact_id = getattr(capture, "artifact_id", None) if capture is not None else None
    elif capture_kind == "post":
        capture = (
            db.query(PostCapture)
            .filter(PostCapture.id == capture_id, PostCapture.is_deleted.is_(False))
            .one_or_none()
        )
        artifact_id = getattr(capture, "response_artifact_id", None) if capture is not None else None
    else:
        return None
    return artifact_id if isinstance(artifact_id, int) else None
