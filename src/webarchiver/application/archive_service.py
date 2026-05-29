from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.application.frontier import FrontierRunner
from webarchiver.application.script_execution import (
    ScriptExecutionService,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.capture.proxy_context import use_capture_proxy
from webarchiver.db.bootstrap import create_tables, ensure_codebooks, ensure_seed_script_registration
from webarchiver.db.models import CrawlProxy, GetArtifact, GetCapture, PostCapture
from webarchiver.application.payload_digest_index import upsert_capture_payload_digest_index
from webarchiver.extract.readable_text import READABLE_TEXT_EXTRACTION_DESCRIPTOR, readability_signal
from webarchiver.replay.urlkey_index import upsert_replay_urlkey_capture_index
from webarchiver.settings import get_settings
from webarchiver.storage.factory import build_artifact_storage


_READABILITY_PREVIEW_BYTES = 65536


def _capture_result_payload(url: str, result: Any) -> dict[str, object]:
    payload = {
        "url": url,
        "script_path": result.script_path,
        "script_id": result.script_id,
        "capture_id": result.capture_id,
        "capture_kind": result.capture_kind,
        "result": result.result or {},
    }
    worker_logs = getattr(result, "worker_logs", None)
    if worker_logs:
        payload["worker_logs"] = list(worker_logs)
    return payload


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
    ) -> None:
        self.script_execution = script_execution or ScriptExecutionService()
        self.frontier_runner = frontier_runner or FrontierRunner()
        self._settings_provider = settings_provider
        self._create_tables = create_tables_fn
        self._ensure_codebooks = ensure_codebooks_fn
        self._ensure_seed_script_registration = ensure_seed_script_registration_fn

    def bootstrap(self, db: Session) -> dict[str, int]:
        self._create_tables()
        self._ensure_codebooks(db)
        scripts_root = Path(self._settings_provider().scripts_root)
        seed_paths = [
            str(scripts_root / "domain" / "example_com.py"),
            str(scripts_root / "domain" / "requests_baseline.py"),
            str(scripts_root / "domain" / "playwright_baseline.py"),
            str(scripts_root / "domain" / "post_baseline.py"),
        ]
        for script_path in seed_paths:
            self._ensure_seed_script_registration(db, script_path)
        return {"seed_script_count": len(seed_paths)}

    def _proxy_url_for_id(self, db: Session, proxy_id: int | None) -> str | None:
        if proxy_id is None:
            return None
        row = (
            db.query(CrawlProxy)
            .filter(CrawlProxy.id == proxy_id, CrawlProxy.is_deleted.is_(False), CrawlProxy.is_active.is_(True))
            .one_or_none()
        )
        if row is None:
            raise ValueError(f"Proxy not found: {proxy_id}")
        return row.proxy_url

    def capture_url(self, db: Session, url: str, *, proxy_id: int | None = None) -> dict[str, object]:
        proxy_url = self._proxy_url_for_id(db, proxy_id)
        try:
            with use_capture_proxy(proxy_url):
                result = self.script_execution.execute_url(db, url=url)
        except TrialExecutionError as exc:
            return {
                "url": url,
                "status": "trial_failed",
                "package_id": exc.package_id,
                "trial_run_id": exc.trial_run_id,
                "error_kind": exc.error_kind,
                "reason": exc.reason,
            }
        if isinstance(result, TrialBlockedResult):
            return {
                "url": url,
                "status": "blocked_trial_quota",
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
                "blocked_url_id": result.blocked_url_id,
                "reason": result.reason,
            }
        if isinstance(result, TrialCapturedResult):
            return {
                "url": url,
                "status": result.status,
                "package_id": result.package_id,
                "trial_run_id": result.trial_run_id,
            }
        upsert_replay_urlkey_capture_index(db, capture_kind=str(result.capture_kind), capture_id=int(result.capture_id))
        upsert_capture_payload_digest_index(db, capture_kind=str(result.capture_kind), capture_id=int(result.capture_id))
        return _capture_result_payload(url, result)

    def capture_url_with_script(
        self,
        db: Session,
        *,
        url: str,
        script_id: int,
        use_worker: bool = False,
        include_readability_signal: bool = False,
    ) -> dict[str, object]:
        result = self.script_execution.execute_with_script(db, url=url, script_id=script_id, use_worker=use_worker)
        upsert_replay_urlkey_capture_index(db, capture_kind=str(result.capture_kind), capture_id=int(result.capture_id))
        upsert_capture_payload_digest_index(db, capture_kind=str(result.capture_kind), capture_id=int(result.capture_id))
        payload = _capture_result_payload(url, result)
        if include_readability_signal:
            readable_text_extraction = _capture_readable_text_extraction(
                db,
                capture_kind=str(result.capture_kind),
                capture_id=int(result.capture_id),
            )
            if readable_text_extraction is not None:
                payload["readable_text_extraction"] = readable_text_extraction
        return payload

    def render_capture(self, db: Session, *, capture_kind: str, capture_id: int) -> str:
        return self.script_execution.render_capture(db, capture_kind=capture_kind, capture_id=capture_id)

    def run_next_frontier(
        self,
        db: Session,
        *,
        proxy_id: int | None = None,
        crawl_job_id: int | None = None,
        worker_id: str | None = None,
        worker_lease_generation: int | None = None,
    ) -> dict[str, object] | None:
        proxy_url = self._proxy_url_for_id(db, proxy_id)
        with use_capture_proxy(proxy_url):
            runner_kwargs: dict[str, object] = {}
            if crawl_job_id is not None:
                runner_kwargs["crawl_job_id"] = crawl_job_id
            if worker_id is not None:
                runner_kwargs["worker_id"] = worker_id
            if worker_lease_generation is not None:
                runner_kwargs["worker_lease_generation"] = worker_lease_generation
            return self.frontier_runner.run_next(db, **runner_kwargs)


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
        db.query(GetArtifact)
        .filter(GetArtifact.id == artifact_id, GetArtifact.is_deleted.is_(False))
        .one_or_none()
    )
    if artifact is None:
        return None
    try:
        raw = build_artifact_storage().get_bytes(artifact.storage_path)
    except FileNotFoundError:
        return None
    preview = raw[:_READABILITY_PREVIEW_BYTES].decode("utf-8", errors="ignore")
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
