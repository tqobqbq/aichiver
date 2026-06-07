from __future__ import annotations

from datetime import UTC, datetime
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from sqlalchemy.orm import Session

from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ContentTypeCode,
    FrontierAttempt,
    FullDomain,
    GetCapture,
    PostCapture,
    SiteAiPackage,
    Url,
)
from webarchiver.replay.render_interpretation import _decode_with_charset_detection
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.site_ai.policy import ApexGenerationSignal, GenerationTriggerPolicy
from webarchiver.site_ai.review_assets import read_global_assets, read_package_assets
from webarchiver.site_ai.routing import route_script_id_for_apex
from webarchiver.site_ai.site_packages import materialize_site_package, site_package_dir, staging_packages_root
from webarchiver.site_ai.tools import SiteAiToolContext, build_site_ai_tool_executor, site_ai_tool_definitions
from webarchiver.site_ai.agent_generation import run_agent_generation
from webarchiver.site_ai.governance import mark_package_rewrite_started, record_refused_generation
from webarchiver.site_ai.path_safety import PathSafetyError, resolve_under
from webarchiver.storage.factory import build_artifact_storage


WorkflowFactory = Callable[[], Any]


def _cli_autonomy_enabled() -> bool:
    """The CLI agent backend is the default; opt out with ``WEBARCHIVER_LLM_BACKEND=http``."""
    return os.environ.get("WEBARCHIVER_LLM_BACKEND", "").strip().lower() not in {"http", "responses", "claude_http"}


def _agent_run_root() -> str:
    configured = os.environ.get("WEBARCHIVER_SITE_AI_RUN_ROOT", "").strip()
    if configured:
        return configured
    repo = Path(_agent_repo_root()).expanduser().resolve(strict=False)
    return str(repo.parent / ".webarchiver-site-ai" / "runs")


def _agent_repo_root() -> str:
    """The repo-root boundary for the agent draft.

    Resolve the REAL git toplevel (what codex ``workspace-write`` would expand its
    writable root to), so a misconfigured ``WEBARCHIVER_LLM_CLI_ROOT`` pointing at a
    repo *subdirectory* can't place the draft inside the real repo. Fall back to the
    configured value (or cwd) when not in a git work tree.
    """
    configured = os.environ.get("WEBARCHIVER_LLM_CLI_ROOT", "").strip() or "."
    return _git_toplevel(configured) or configured


def _git_toplevel(start: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "-C", start, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    top = result.stdout.strip()
    return top if result.returncode == 0 and top else None


def _agent_run_id(apex: ApexDomain, now: datetime) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (apex.apex_hostname or "apex").lower()).strip("-") or "apex"
    return f"wa-siteai-{slug}-select-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}"


def _agent_max_switches() -> int:
    return _positive_env_int("WEBARCHIVER_SITE_AI_AGENT_MAX_SWITCHES", default=3)


def _agent_max_draft_bytes() -> int:
    return _positive_env_int("WEBARCHIVER_SITE_AI_AGENT_MAX_DRAFT_BYTES", default=10_485_760)


def _positive_env_int(name: str, *, default: int) -> int:
    try:
        value = int(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def _agent_evidence(apex: ApexDomain, samples: list[dict], *, signal: ApexGenerationSignal | None = None) -> dict[str, object]:
    """Compact, raw-HTML-free read-only evidence budgeted to the agent (§4.4)."""
    evidence: dict[str, object] = {
        "apex_hostname": apex.apex_hostname,
        "apex_domain_id": apex.id,
        "sample_count": len(samples),
        "samples": [_compact_evidence_sample(sample) for sample in samples[:20] if isinstance(sample, dict)],
        "raw_html_included": False,
    }
    if signal is not None:
        evidence["counts"] = {
            "successful_html_url_count": signal.successful_html_url_count,
            "successful_url_count": signal.successful_url_count,
            "failed_only_url_count": signal.failed_only_url_count,
        }
        evidence["trigger"] = signal.trigger
    return evidence


def _compact_evidence_sample(sample: dict) -> dict[str, object]:
    body = sample.get("html") or sample.get("text") or ""
    return {
        "url": sample.get("url"),
        "content_type": sample.get("content_type"),
        "http_status": sample.get("http_status"),
        "chars": len(body) if isinstance(body, str) else 0,
    }


def _agent_review_package_root(generation_result: dict[str, object]) -> Path | None:
    lease = generation_result.get("lease")
    if not isinstance(lease, dict):
        return None
    draft_root = lease.get("draft_root")
    if not isinstance(draft_root, str) or not draft_root.strip():
        return None
    try:
        return resolve_under(draft_root, "site_package", label="agent review package root")
    except PathSafetyError as exc:
        raise RuntimeError(str(exc)) from exc


class SiteAiCrawlerGenerationService:
    """Threshold-triggered per-site crawler generation.

    The service owns mainline-3 orchestration: count apex-domain crawl
    evidence, call the generated-script workflow once an apex qualifies, and
    materialize the generated output as a staging site package. Production
    routing is left to the review/approval gate.
    """

    def __init__(
        self,
        *,
        policy: GenerationTriggerPolicy | None = None,
        workflow_factory: WorkflowFactory | None = None,
        storage_factory: Callable[[], Any] = build_artifact_storage,
        archive_service_factory: Callable[[], Any] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        agent_generation_fn: Callable[..., dict[str, object]] | None = None,
        agent_backend: Callable[[], bool] | None = None,
    ) -> None:
        self.policy = policy or GenerationTriggerPolicy()
        self._workflow_factory = workflow_factory or _default_workflow_factory
        self._storage_factory = storage_factory
        self._archive_service_factory = archive_service_factory or _default_archive_service_factory
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._agent_generation_fn = agent_generation_fn or run_agent_generation
        self._agent_backend = agent_backend or _cli_autonomy_enabled

    def maybe_generate_after_capture_result(
        self,
        db: Session,
        result: dict[str, object],
        *,
        url: str | None = None,
    ) -> dict[str, object] | None:
        if not isinstance(db, Session) or not isinstance(result, dict):
            return None
        if _is_trial_or_blocked_result(result):
            return None
        apex_id = self._apex_id_from_result(db, result, url=url)
        if apex_id is None:
            return None
        return self.maybe_generate_for_apex_id(db, apex_id)

    def maybe_generate_for_apex_id(self, db: Session, apex_domain_id: int) -> dict[str, object] | None:
        if not isinstance(db, Session):
            return None
        apex = (
            db.query(ApexDomain)
            .filter(ApexDomain.id == apex_domain_id, ApexDomain.is_deleted.is_(False))
            .one_or_none()
        )
        if apex is None:
            return None
        signal = self.generation_signal(db, apex)
        if not signal.eligible:
            return {"status": "not_eligible", "apex_domain_id": apex.id, "signal": signal.as_dict()}
        return self.generate_for_apex(db, apex, signal)

    def request_generation_for_apex(
        self,
        db: Session,
        *,
        apex_domain_id: int | None = None,
        apex_hostname: str | None = None,
    ) -> dict[str, object]:
        apex = _apex_for_generation_request(db, apex_domain_id=apex_domain_id, apex_hostname=apex_hostname)
        signal = self.generation_signal(db, apex)
        if not signal.eligible and signal.reason.startswith("site_ai_package_"):
            return {"status": "not_eligible", "apex_domain_id": apex.id, "signal": signal.as_dict()}
        manual_signal = ApexGenerationSignal(
            eligible=True,
            reason="manual_request",
            trigger="manual_request",
            successful_html_url_count=signal.successful_html_url_count,
            successful_url_count=signal.successful_url_count,
            failed_only_url_count=signal.failed_only_url_count,
            route_script_id=signal.route_script_id,
        )
        return self.generate_for_apex(db, apex, manual_signal)

    def generation_signal(self, db: Session, apex: ApexDomain) -> ApexGenerationSignal:
        route_script_id = route_script_id_for_apex(apex)
        pending_site_ai_package = _pending_site_ai_package(db, apex_domain_id=apex.id)
        successful_html_url_count = len(
            _successful_url_ids(
                db,
                apex_domain_id=apex.id,
                limit=self.policy.successful_html_url_threshold,
                html_only=True,
            )
        )
        successful_url_count = len(
            _successful_url_ids(
                db,
                apex_domain_id=apex.id,
                limit=self.policy.successful_url_threshold,
                html_only=False,
            )
        )
        failed_only_url_count = len(
            _failed_only_url_ids(
                db,
                apex_domain_id=apex.id,
                limit=self.policy.failed_only_url_threshold,
            )
        )
        if route_script_id:
            return ApexGenerationSignal(
                eligible=False,
                reason="already_routed",
                trigger=None,
                successful_html_url_count=successful_html_url_count,
                successful_url_count=successful_url_count,
                failed_only_url_count=failed_only_url_count,
                route_script_id=route_script_id,
            )
        if pending_site_ai_package is not None:
            return ApexGenerationSignal(
                eligible=False,
                reason=f"site_ai_package_{pending_site_ai_package.status}",
                trigger=None,
                successful_html_url_count=successful_html_url_count,
                successful_url_count=successful_url_count,
                failed_only_url_count=failed_only_url_count,
                route_script_id=route_script_id,
            )
        if successful_html_url_count >= self.policy.successful_html_url_threshold:
            trigger = "successful_html_url_threshold"
        elif successful_url_count >= self.policy.successful_url_threshold:
            trigger = "successful_url_threshold"
        elif failed_only_url_count >= self.policy.failed_only_url_threshold:
            trigger = "failed_only_url_threshold"
        else:
            trigger = None
        return ApexGenerationSignal(
            eligible=trigger is not None,
            reason=trigger or "thresholds_not_met",
            trigger=trigger,
            successful_html_url_count=successful_html_url_count,
            successful_url_count=successful_url_count,
            failed_only_url_count=failed_only_url_count,
            route_script_id=route_script_id,
        )

    def generate_for_apex(
        self,
        db: Session,
        apex: ApexDomain,
        signal: ApexGenerationSignal,
    ) -> dict[str, object]:
        if route_script_id_for_apex(apex):
            return {"status": "skipped", "reason": "already_routed", "apex_domain_id": apex.id}

        self._write_generation_note(
            apex,
            status="running",
            signal=signal,
            extra={"started_at": self._now_fn().isoformat()},
        )
        db.commit()

        samples = self._build_samples(db, apex_domain_id=apex.id, trigger=signal.trigger)
        if not samples:
            self._write_generation_note(
                apex,
                status="skipped",
                signal=signal,
                extra={"reason": "no_usable_samples", "finished_at": self._now_fn().isoformat()},
            )
            db.commit()
            return {
                "status": "skipped",
                "reason": "no_usable_samples",
                "apex_domain_id": apex.id,
                "signal": signal.as_dict(),
            }

        try:
            using_agent_backend = self._agent_backend()
            http_staging_root: Path | None = None
            if using_agent_backend:
                generation_result = self._agent_generation_fn(
                    db,
                    apex=apex,
                    run_root=_agent_run_root(),
                    run_id=_agent_run_id(apex, self._now_fn()),
                    evidence=_agent_evidence(apex, samples, signal=signal),
                    repo_root=_agent_repo_root(),
                    max_switches=_agent_max_switches(),
                    max_draft_bytes=_agent_max_draft_bytes(),
                )
            else:
                workflow = self._workflow_factory()
                storage = self._storage_factory()
                http_staging_root = staging_packages_root() / _agent_run_id(apex, self._now_fn())
                package_path = str(site_package_dir(apex.id, root=http_staging_root))
                tool_context = SiteAiToolContext(
                    db=db,
                    apex_domain_id=apex.id,
                    apex_hostname=apex.apex_hostname,
                    storage=storage,
                    archive_service=self._archive_service_factory(),
                    package_path=package_path,
                    script_table_names=(),
                )
                generation_result = workflow.create_and_optionally_trial(
                    db,
                    samples=samples,
                    suggested_script_name=_suggested_script_name(apex.apex_hostname),
                    apex_domain=apex.apex_hostname,
                    trial_urls=_trial_urls_from_samples(samples, limit=self.policy.trial_url_limit),
                    summarize_samples=True,
                    use_generated_spec=True,
                    max_repair_attempts=1,
                    max_evaluation_repair_cycles=1,
                    site_ai_context=_site_ai_generation_context(package_path),
                    site_ai_tools=site_ai_tool_definitions(),
                    site_ai_tool_executor=build_site_ai_tool_executor(tool_context),
                )
            if generation_result.get("status") == "refused":
                package = record_refused_generation(
                    db,
                    apex_domain_id=apex.id,
                    apex_hostname=apex.apex_hostname,
                    package_dir=_refusal_package_dir(apex.id),
                    generated_spec=_dict_or_none(generation_result.get("generated_spec")),
                    refusal=_dict_or_empty(generation_result.get("refusal")),
                )
                self._write_generation_note(
                    apex,
                    status="refused",
                    signal=signal,
                    extra={
                        "site_package_id": package.id,
                        "finished_at": self._now_fn().isoformat(),
                        "refusal": generation_result.get("refusal"),
                    },
                )
                db.commit()
                return {
                    "status": "refused",
                    "apex_domain_id": apex.id,
                    "apex_hostname": apex.apex_hostname,
                    "signal": signal.as_dict(),
                    "site_package_id": package.id,
                    "refusal": generation_result.get("refusal"),
                }
            script_id = _int_or_none(generation_result.get("script_id"))
            script_path = generation_result.get("script_path")
            if script_id is None or not isinstance(script_path, str) or not script_path:
                raise RuntimeError("generated workflow did not return script_id and script_path")
            review_root = _agent_review_package_root(generation_result) or http_staging_root
            if review_root is None:
                raise RuntimeError("no non-production staging root for materialization; refusing to write production (fail closed)")
            folder = materialize_site_package(
                db,
                script_id=script_id,
                source_script_path=script_path,
                apex_hostname=apex.apex_hostname,
                apex_domain_id=apex.id,
                generated_spec=generation_result.get("generated_spec"),
                template_structure=_template_structure_from_result(generation_result),
                root=review_root,
            )
            self._write_generation_note(
                apex,
                status="staging",
                signal=signal,
                extra={
                    "script_id": script_id,
                    "script_path": folder["script_path"],
                    "folder_id": folder["folder_id"],
                    "site_package_id": folder.get("site_package_id"),
                    "trial_run_id": folder.get("trial_run_id"),
                    "finished_at": self._now_fn().isoformat(),
                    "acceptance": generation_result.get("acceptance"),
                },
            )
            db.commit()
            generation_result["script_path"] = folder["script_path"]
            generation_result["script_folder"] = folder
            return {
                "status": "staging",
                "apex_domain_id": apex.id,
                "apex_hostname": apex.apex_hostname,
                "route_script_id": route_script_id_for_apex(apex),
                "signal": signal.as_dict(),
                "script_id": script_id,
                "script_path": folder["script_path"],
                "script_folder": folder,
                "site_package_id": folder.get("site_package_id"),
                "trial_run_id": folder.get("trial_run_id"),
                "acceptance": generation_result.get("acceptance"),
            }
        except Exception as exc:
            db.rollback()
            apex = db.query(ApexDomain).filter(ApexDomain.id == apex.id).one_or_none() or apex
            self._write_generation_note(
                apex,
                status="failed",
                signal=signal,
                extra={
                    "error_kind": type(exc).__name__,
                    "error": str(exc)[:500],
                    "finished_at": self._now_fn().isoformat(),
                },
            )
            db.commit()
            return {
                "status": "failed",
                "apex_domain_id": apex.id,
                "apex_hostname": apex.apex_hostname,
                "signal": signal.as_dict(),
                "error_kind": type(exc).__name__,
                "error": str(exc)[:500],
            }

    def rewrite_frozen_package(
        self,
        db: Session,
        *,
        package_id: int,
        instruction: str | None = None,
    ) -> dict[str, object]:
        package = db.query(SiteAiPackage).filter(SiteAiPackage.id == package_id).one_or_none()
        if package is None:
            raise LookupError("site AI package not found")
        if package.status != "frozen":
            raise ValueError("site AI package must be frozen before rewrite")
        apex = db.query(ApexDomain).filter(ApexDomain.id == package.apex_domain_id).one()
        samples = self._build_samples(db, apex_domain_id=apex.id, trigger="rewrite")
        if not samples:
            raise ValueError("no usable samples for rewrite")
        rewrite_context = _rewrite_context(package, instruction=instruction)
        using_agent_backend = self._agent_backend()
        http_staging_root: Path | None = None
        if using_agent_backend:
            generation_result = self._agent_generation_fn(
                db,
                apex=apex,
                run_root=_agent_run_root(),
                run_id=_agent_run_id(apex, self._now_fn()),
                    evidence={**_agent_evidence(apex, samples), "rewrite_context": rewrite_context},
                    repo_root=_agent_repo_root(),
                    max_switches=_agent_max_switches(),
                    max_draft_bytes=_agent_max_draft_bytes(),
                )
        else:
            workflow = self._workflow_factory()
            storage = self._storage_factory()
            http_staging_root = staging_packages_root() / _agent_run_id(apex, self._now_fn())
            package_path = str(site_package_dir(apex.id, root=http_staging_root))
            tool_context = SiteAiToolContext(
                db=db,
                apex_domain_id=apex.id,
                apex_hostname=apex.apex_hostname,
                storage=storage,
                archive_service=self._archive_service_factory(),
                package_path=package_path,
                script_table_names=_script_table_names(package),
            )
            generation_result = workflow.create_and_optionally_trial(
                db,
                samples=samples,
                suggested_script_name=_suggested_script_name(apex.apex_hostname),
                apex_domain=apex.apex_hostname,
                trial_urls=_trial_urls_from_samples(samples, limit=self.policy.trial_url_limit),
                summarize_samples=True,
                use_generated_spec=True,
                max_repair_attempts=1,
                max_evaluation_repair_cycles=1,
                rewrite_context=rewrite_context,
                site_ai_context=_site_ai_generation_context(package_path),
                site_ai_tools=site_ai_tool_definitions(),
                site_ai_tool_executor=build_site_ai_tool_executor(tool_context),
            )
        if generation_result.get("status") == "refused":
            refused = record_refused_generation(
                db,
                apex_domain_id=apex.id,
                apex_hostname=apex.apex_hostname,
                package_dir=_refusal_package_dir(apex.id),
                generated_spec=_dict_or_none(generation_result.get("generated_spec")),
                refusal=_dict_or_empty(generation_result.get("refusal")),
            )
            mark_package_rewrite_started(db, package=package, rewrite_package_id=refused.id)
            db.commit()
            return {"status": "refused", "site_package_id": refused.id, "refusal": generation_result.get("refusal")}
        script_id = _int_or_none(generation_result.get("script_id"))
        script_path = generation_result.get("script_path")
        if script_id is None or not isinstance(script_path, str) or not script_path:
            raise RuntimeError("generated workflow did not return script_id and script_path")
        review_root = _agent_review_package_root(generation_result) or http_staging_root
        if review_root is None:
            raise RuntimeError("no non-production staging root for rewrite materialization; refusing to write production (fail closed)")
        folder = materialize_site_package(
            db,
            script_id=script_id,
            source_script_path=script_path,
            apex_hostname=apex.apex_hostname,
            apex_domain_id=apex.id,
            generated_spec=generation_result.get("generated_spec"),
            template_structure=_template_structure_from_result(generation_result),
            root=review_root,
        )
        new_package = db.query(SiteAiPackage).filter(SiteAiPackage.id == folder.get("site_package_id")).one()
        new_package.rewrite_failures = package.rewrite_failures
        mark_package_rewrite_started(db, package=package, rewrite_package_id=new_package.id)
        apex.status = "active"
        db.commit()
        return {
            "status": "staging",
            "apex_domain_id": apex.id,
            "apex_hostname": apex.apex_hostname,
            "previous_package_id": package.id,
            "site_package_id": new_package.id,
            "trial_run_id": folder.get("trial_run_id"),
            "script_id": script_id,
            "script_path": folder["script_path"],
            "rewrite_context": rewrite_context,
        }

    def _build_samples(
        self,
        db: Session,
        *,
        apex_domain_id: int,
        trigger: str | None,
    ) -> list[dict[str, object]]:
        samples = _successful_capture_samples(
            db,
            apex_domain_id=apex_domain_id,
            limit=self.policy.sample_limit,
            storage=self._storage_factory(),
        )
        if samples:
            return samples
        if trigger == "failed_only_url_threshold":
            return _failed_url_samples(db, apex_domain_id=apex_domain_id, limit=self.policy.sample_limit)
        return _successful_url_only_samples(db, apex_domain_id=apex_domain_id, limit=self.policy.sample_limit)

    def _apex_id_from_result(
        self,
        db: Session,
        result: dict[str, object],
        *,
        url: str | None,
    ) -> int | None:
        capture_id = _int_or_none(result.get("capture_id"))
        capture_kind = str(result.get("capture_kind") or "").strip().lower()
        if capture_id is not None and capture_kind:
            apex_id = _apex_id_for_capture(db, capture_kind=capture_kind, capture_id=capture_id)
            if apex_id is not None:
                return apex_id
        attempt_id = _int_or_none(result.get("frontier_attempt_id"))
        if attempt_id is not None:
            attempt = db.query(FrontierAttempt).filter(FrontierAttempt.id == attempt_id).one_or_none()
            if attempt is not None:
                return _apex_id_for_url_id(db, attempt.url_id)
        audit = result.get("frontier_decision_audit")
        if isinstance(audit, dict):
            selected_url_id = _int_or_none(audit.get("selected_url_id"))
            if selected_url_id is not None:
                apex_id = _apex_id_for_url_id(db, selected_url_id)
                if apex_id is not None:
                    return apex_id
        if isinstance(url, str) and url.strip():
            apex_hostname = extract_apex_domain(url)
            row = db.query(ApexDomain).filter(ApexDomain.apex_hostname == apex_hostname).one_or_none()
            return row.id if row is not None else None
        return None

    def _write_generation_note(
        self,
        apex: ApexDomain,
        *,
        status: str,
        signal: ApexGenerationSignal,
        extra: dict[str, object],
    ) -> None:
        notes = dict(apex.notes_json or {})
        notes["site_ai_generation"] = {
            "profile": "site-ai-generation-state-v1",
            "status": status,
            "signal": signal.as_dict(),
            **extra,
        }
        apex.notes_json = notes


def _default_workflow_factory() -> Any:
    from webarchiver.site_ai.generated_workflow import GeneratedScriptWorkflow

    return GeneratedScriptWorkflow()


def _default_archive_service_factory() -> Any:
    from webarchiver.application.archive_service import ArchiveService

    return ArchiveService()


def _site_ai_generation_context(package_path: str) -> dict[str, object]:
    return {
        "profile": "site-ai-generation-context-v1",
        "global_assets": read_global_assets(),
        "local_assets": read_package_assets(package_path),
        "raw_html_included": False,
    }


def _is_trial_or_blocked_result(result: dict[str, object]) -> bool:
    status = str(result.get("status") or "").strip()
    return status in {"trial_captured", "trial_failed", "blocked_trial_quota"}


def _successful_url_ids(
    db: Session,
    *,
    apex_domain_id: int,
    limit: int,
    html_only: bool,
) -> set[int]:
    url_ids: set[int] = set()
    _extend_limited(url_ids, _successful_get_url_ids(db, apex_domain_id, limit=limit, html_only=html_only), limit)
    if len(url_ids) < limit:
        _extend_limited(url_ids, _successful_post_url_ids(db, apex_domain_id, limit=limit, html_only=html_only), limit)
    return url_ids


def _successful_get_url_ids(
    db: Session,
    apex_domain_id: int,
    *,
    limit: int,
    html_only: bool,
) -> list[int]:
    query = (
        db.query(GetCapture.url_id)
        .join(Url, Url.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == apex_domain_id,
            GetCapture.is_deleted.is_(False),
            GetCapture.status == CaptureStatus.COMPLETED,
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
        )
    )
    if html_only:
        query = query.join(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code).filter(
            _html_content_type_filter(ContentTypeCode.name)
        )
    return [int(row[0]) for row in query.distinct().limit(limit).all()]


def _successful_post_url_ids(
    db: Session,
    apex_domain_id: int,
    *,
    limit: int,
    html_only: bool,
) -> list[int]:
    query = (
        db.query(PostCapture.url_id)
        .join(Url, Url.id == PostCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == apex_domain_id,
            PostCapture.is_deleted.is_(False),
            PostCapture.status == CaptureStatus.COMPLETED,
            PostCapture.http_status >= 200,
            PostCapture.http_status < 300,
        )
    )
    if html_only:
        query = query.join(ContentTypeCode, ContentTypeCode.id == PostCapture.content_type_code).filter(
            _html_content_type_filter(ContentTypeCode.name)
        )
    return [int(row[0]) for row in query.distinct().limit(limit).all()]


def _failed_only_url_ids(db: Session, *, apex_domain_id: int, limit: int) -> set[int]:
    rows = (
        db.query(Url.id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == apex_domain_id,
            Url.is_deleted.is_(False),
            Url.last_success_at.is_(None),
            Url.last_error_kind.isnot(None),
            Url.consecutive_failures > 0,
        )
        .distinct()
        .limit(limit)
        .all()
    )
    return {int(row[0]) for row in rows}


def _successful_capture_samples(
    db: Session,
    *,
    apex_domain_id: int,
    limit: int,
    storage: Any,
) -> list[dict[str, object]]:
    samples: list[dict[str, object]] = []
    rows = (
        db.query(GetCapture, Url, ContentTypeCode.name)
        .join(Url, Url.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == apex_domain_id,
            GetCapture.is_deleted.is_(False),
            GetCapture.status == CaptureStatus.COMPLETED,
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
            GetCapture.artifact_id.isnot(None),
        )
        .order_by(GetCapture.id.asc())
        .limit(max(limit * 3, limit))
        .all()
    )
    rows = sorted(rows, key=lambda row: (0 if _is_html_content_type(row[2]) else 1, row[0].id))
    for capture, url, content_type in rows:
        sample = _sample_from_get_capture(db, capture, url, content_type=content_type, storage=storage)
        if sample is not None:
            samples.append(sample)
        if len(samples) >= limit:
            break
    return samples


def _sample_from_get_capture(
    db: Session,
    capture: GetCapture,
    url: Url,
    *,
    content_type: str | None,
    storage: Any,
) -> dict[str, object] | None:
    if capture.artifact_id is None:
        return None
    artifact = (
        db.query(Artifact)
        .filter(Artifact.id == capture.artifact_id, Artifact.is_deleted.is_(False))
        .one_or_none()
    )
    if artifact is None:
        return None
    try:
        raw = storage.get_bytes(artifact.storage_path)
    except FileNotFoundError:
        return None
    normalized_content_type = (content_type or "text/html").split(";", 1)[0].strip().lower()
    decoded, decoded_ok, _ = _decode_with_charset_detection(raw, content_type=content_type or "text/html")
    if not decoded_ok or decoded is None:
        return None
    sample: dict[str, object] = {
        "url": capture.final_url or url.original_url,
        "content_type": normalized_content_type,
        "http_status": capture.http_status,
        "source_capture_id": capture.id,
        "capture_kind": "get",
    }
    if _is_html_content_type(content_type):
        sample["html"] = decoded
    else:
        sample["text"] = decoded
    return sample


def _successful_url_only_samples(db: Session, *, apex_domain_id: int, limit: int) -> list[dict[str, object]]:
    rows = (
        db.query(Url)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == apex_domain_id,
            Url.is_deleted.is_(False),
            Url.last_success_at.isnot(None),
        )
        .order_by(Url.id.asc())
        .limit(limit)
        .all()
    )
    return [{"url": row.original_url, "source": "successful_url_without_decodable_capture"} for row in rows]


def _failed_url_samples(db: Session, *, apex_domain_id: int, limit: int) -> list[dict[str, object]]:
    rows = (
        db.query(Url)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .filter(
            FullDomain.apex_domain_id == apex_domain_id,
            Url.is_deleted.is_(False),
            Url.last_success_at.is_(None),
            Url.last_error_kind.isnot(None),
            Url.consecutive_failures > 0,
        )
        .order_by(Url.id.asc())
        .limit(limit)
        .all()
    )
    return [
        {
            "url": row.original_url,
            "failure": True,
            "error_kind": row.last_error_kind,
            "consecutive_failures": row.consecutive_failures,
        }
        for row in rows
    ]


def _apex_id_for_capture(db: Session, *, capture_kind: str, capture_id: int) -> int | None:
    capture: Any
    if capture_kind == "get":
        capture = db.query(GetCapture).filter(GetCapture.id == capture_id).one_or_none()
    elif capture_kind == "post":
        capture = db.query(PostCapture).filter(PostCapture.id == capture_id).one_or_none()
    else:
        return None
    if capture is None:
        return None
    return _apex_id_for_url_id(db, capture.url_id)


def _apex_id_for_url_id(db: Session, url_id: int | None) -> int | None:
    if url_id is None:
        return None
    row = (
        db.query(FullDomain.apex_domain_id)
        .join(Url, Url.full_domain_id == FullDomain.id)
        .filter(Url.id == url_id)
        .one_or_none()
    )
    return int(row[0]) if row is not None else None


def _html_content_type_filter(column: Any) -> Any:
    lowered = column.ilike("text/html%")
    return lowered | column.ilike("application/xhtml+xml%")


def _is_html_content_type(content_type: str | None) -> bool:
    text = (content_type or "").split(";", 1)[0].strip().lower()
    return text in {"text/html", "application/xhtml+xml"}


def _extend_limited(target: set[int], values: list[int], limit: int) -> None:
    for value in values:
        target.add(int(value))
        if len(target) >= limit:
            return


def _suggested_script_name(apex_hostname: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_]+", "_", apex_hostname.strip().lower()).strip("_")
    if not normalized:
        normalized = "unknown_site"
    if normalized[0].isdigit():
        normalized = f"site_{normalized}"
    return f"site_ai_{normalized}_crawler"


def _trial_urls_from_samples(samples: list[dict[str, object]], *, limit: int) -> list[str]:
    urls: list[str] = []
    for sample in samples:
        url = sample.get("url")
        if isinstance(url, str) and url.strip() and url not in urls:
            urls.append(url)
        if len(urls) >= limit:
            break
    return urls


def _refusal_package_dir(apex_domain_id: int) -> Path:
    from webarchiver.site_ai.site_packages import site_package_dir

    path = site_package_dir(apex_domain_id)
    (path / "reviews").mkdir(parents=True, exist_ok=True)
    return path


def _rewrite_context(package: SiteAiPackage, *, instruction: str | None) -> dict[str, object]:
    context = {
        "profile": "site-ai-rewrite-context-v1",
        "previous_package_id": package.id,
        "previous_status": package.status,
        "rewrite_failures": package.rewrite_failures,
        "failure_summary": package.failure_summary_json or {},
        "change_plan": package.change_plan_json or {},
        "raw_html_included": False,
    }
    if instruction is not None and instruction.strip():
        context["human_instruction"] = instruction.strip()[:1000]
    return context


def _dict_or_none(value: object) -> dict[str, object] | None:
    return dict(value) if isinstance(value, dict) else None


def _dict_or_empty(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, dict) else {}


def _template_structure_from_result(result: object) -> dict | None:
    profile = result.get("profile") if isinstance(result, dict) else None
    structure = profile.get("template_structure") if isinstance(profile, dict) else None
    return structure if isinstance(structure, dict) and structure else None


def _script_table_names(package: SiteAiPackage) -> tuple[str, ...]:
    plan = package.change_plan_json if isinstance(package.change_plan_json, dict) else {}
    data_policy = plan.get("data_policy") if isinstance(plan.get("data_policy"), dict) else {}
    tables = data_policy.get("custom_tables") if isinstance(data_policy, dict) else []
    if not isinstance(tables, list):
        return ()
    return tuple(str(table).strip() for table in tables if isinstance(table, str) and table.strip())


def _pending_site_ai_package(db: Session, *, apex_domain_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status.in_(("staging", "candidate", "frozen", "refused")),
        )
        .order_by(SiteAiPackage.id.desc())
        .first()
    )


def _apex_for_generation_request(
    db: Session,
    *,
    apex_domain_id: int | None,
    apex_hostname: str | None,
) -> ApexDomain:
    query = db.query(ApexDomain).filter(ApexDomain.is_deleted.is_(False))
    if apex_domain_id is not None:
        row = query.filter(ApexDomain.id == apex_domain_id).one_or_none()
    elif apex_hostname is not None and apex_hostname.strip():
        row = query.filter(ApexDomain.apex_hostname == apex_hostname.strip().lower().strip(".")).one_or_none()
    else:
        raise ValueError("apex_domain_id or apex_hostname is required")
    if row is None:
        raise LookupError("apex domain not found")
    return row


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None
