from __future__ import annotations

from datetime import UTC, datetime
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from sqlalchemy.orm import Session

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
from webarchiver.script_runtime.loader import load_script_module
from webarchiver.scheduler.domain_identity import extract_apex_domain
from webarchiver.site_ai.policy import ApexGenerationSignal, GenerationTriggerPolicy
from webarchiver.site_ai.routing import route_script_id_for_apex
from webarchiver.site_ai.site_packages import SitePackageError, materialize_site_package
from webarchiver.site_ai.agent_generation import run_agent_generation
from webarchiver.site_ai.governance import mark_package_rewrite_started, record_refused_generation
from webarchiver.site_ai.path_safety import PathSafetyError, resolve_under
from webarchiver.storage.factory import build_artifact_storage


WorkflowFactory = Callable[[], Any]
ROUND_TRIP_SAMPLE_LIMIT = 10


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
        storage_factory: Callable[[], Any] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        agent_generation_fn: Callable[..., dict[str, object]] | None = None,
    ) -> None:
        self.policy = policy or GenerationTriggerPolicy()
        self._storage_factory = storage_factory or build_artifact_storage
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._agent_generation_fn = agent_generation_fn or run_agent_generation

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
            success_count=signal.success_count,
            failure_count=signal.failure_count,
            generation_score=signal.generation_score,
            site_ai_generation_attempt_count=signal.site_ai_generation_attempt_count,
            next_generation_score=signal.next_generation_score,
            route_script_id=signal.route_script_id,
        )
        return self.generate_for_apex(db, apex, manual_signal)

    def generation_signal(self, db: Session, apex: ApexDomain) -> ApexGenerationSignal:
        route_script_id = route_script_id_for_apex(apex)
        pending_site_ai_package = _pending_site_ai_package(db, apex_domain_id=apex.id)
        success_count = int(apex.success_count or 0)
        failure_count = int(apex.failure_count or 0)
        attempt_count = int(getattr(apex, "site_ai_generation_attempt_count", 0) or 0)
        generation_score = success_count * self.policy.success_score_weight + failure_count * self.policy.failure_score_weight
        next_generation_score = (attempt_count + 1) * self.policy.generation_score_threshold

        def _signal(*, eligible: bool, reason: str, trigger: str | None) -> ApexGenerationSignal:
            return ApexGenerationSignal(
                eligible=eligible,
                reason=reason,
                trigger=trigger,
                success_count=success_count,
                failure_count=failure_count,
                generation_score=generation_score,
                site_ai_generation_attempt_count=attempt_count,
                next_generation_score=next_generation_score,
                route_script_id=route_script_id,
            )

        if route_script_id:
            return _signal(eligible=False, reason="already_routed", trigger=None)
        if pending_site_ai_package is not None:
            return _signal(eligible=False, reason=f"site_ai_package_{pending_site_ai_package.status}", trigger=None)
        if generation_score > next_generation_score:
            return _signal(eligible=True, reason="generation_score_threshold", trigger="generation_score_threshold")
        return _signal(eligible=False, reason="generation_score_below_attempt_threshold", trigger=None)

    def generate_for_apex(
        self,
        db: Session,
        apex: ApexDomain,
        signal: ApexGenerationSignal,
    ) -> dict[str, object]:
        if route_script_id_for_apex(apex):
            return {"status": "skipped", "reason": "already_routed", "apex_domain_id": apex.id}

        apex.site_ai_generation_attempt_count = int(getattr(apex, "site_ai_generation_attempt_count", 0) or 0) + 1
        self._write_generation_note(
            apex,
            status="running",
            signal=signal,
            extra={
                "started_at": self._now_fn().isoformat(),
                "site_ai_generation_attempt_count": apex.site_ai_generation_attempt_count,
            },
        )
        db.commit()

        try:
            generation_result = self._agent_generation_fn(
                db,
                apex=apex,
                run_root=_agent_run_root(),
                run_id=_agent_run_id(apex, self._now_fn()),
                repo_root=_agent_repo_root(),
                max_switches=_agent_max_switches(),
                max_draft_bytes=_agent_max_draft_bytes(),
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
            review_root = _agent_review_package_root(generation_result)
            if review_root is None:
                raise RuntimeError("no non-production staging root for materialization; refusing to write production (fail closed)")
            authored = _authored(generation_result)
            round_trip_samples = _round_trip_samples_for_apex(
                db,
                apex_domain_id=apex.id,
                scripts=authored["scripts"],
                codecs=authored["codecs"],
                router_path=authored["router"],
                storage_factory=self._storage_factory,
            )
            folder = materialize_site_package(
                db,
                script_id=script_id,
                scripts=authored["scripts"],
                codecs=authored["codecs"],
                router_path=authored["router"],
                apex_hostname=apex.apex_hostname,
                apex_domain_id=apex.id,
                root=review_root,
                round_trip_samples_by_codec=round_trip_samples,
                crawler_supersedes=_crawler_supersedes(authored),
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
        rewrite_context = _rewrite_context(package, instruction=instruction)
        generation_result = self._agent_generation_fn(
            db,
            apex=apex,
            run_root=_agent_run_root(),
            run_id=_agent_run_id(apex, self._now_fn()),
            context={"rewrite_context": rewrite_context},
            repo_root=_agent_repo_root(),
            max_switches=_agent_max_switches(),
            max_draft_bytes=_agent_max_draft_bytes(),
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
        review_root = _agent_review_package_root(generation_result)
        if review_root is None:
            raise RuntimeError("no non-production staging root for rewrite materialization; refusing to write production (fail closed)")
        authored = _authored(generation_result)
        round_trip_samples = _round_trip_samples_for_apex(
            db,
            apex_domain_id=apex.id,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            storage_factory=self._storage_factory,
        )
        folder = materialize_site_package(
            db,
            script_id=script_id,
            scripts=authored["scripts"],
            codecs=authored["codecs"],
            router_path=authored["router"],
            apex_hostname=apex.apex_hostname,
            apex_domain_id=apex.id,
            root=review_root,
            round_trip_samples_by_codec=round_trip_samples,
            crawler_supersedes=_crawler_supersedes(authored),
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


def _is_trial_or_blocked_result(result: dict[str, object]) -> bool:
    status = str(result.get("status") or "").strip()
    return status in {"trial_captured", "trial_failed", "blocked_trial_quota"}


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


def _authored(result: dict[str, object]) -> dict[str, object]:
    authored = result.get("authored") if isinstance(result, dict) else None
    if not isinstance(authored, dict) or not authored.get("scripts") or not authored.get("codecs") or not authored.get("router"):
        raise RuntimeError("agent generation result is missing authored scripts/codecs/router")
    return authored


def _crawler_supersedes(authored: dict[str, object]) -> dict[str, int]:
    raw = authored.get("supersedes")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in raw.items():
        label = str(key or "").strip()
        if not label:
            raise SitePackageError("crawler supersedes keys must be non-empty script names, stems, or codec names")
        if isinstance(value, bool):
            raise SitePackageError("crawler supersedes values must be positive script ids")
        try:
            script_id = int(value)
        except (TypeError, ValueError) as exc:
            raise SitePackageError("crawler supersedes values must be positive script ids") from exc
        if script_id <= 0:
            raise SitePackageError("crawler supersedes values must be positive script ids")
        out[label] = script_id
    return out


def _round_trip_samples_for_apex(
    db: Session,
    *,
    apex_domain_id: int,
    scripts: list[str],
    codecs: list[str],
    router_path: str,
    storage_factory: Callable[[], Any],
) -> dict[str, list[dict[str, str]]]:
    samples = _historical_html_samples_for_apex(
        db,
        apex_domain_id=apex_domain_id,
        storage_factory=storage_factory,
        limit=ROUND_TRIP_SAMPLE_LIMIT,
    )
    if not samples:
        raise SitePackageError("site package materialization requires at least one historical HTML round-trip sample")

    script_codecs = _script_codec_names(scripts=scripts, codecs=codecs)
    if len(script_codecs) == 1:
        return {next(iter(script_codecs.values())): samples}

    grouped = _route_samples_to_codecs(samples, script_codecs=script_codecs, router_path=router_path)
    missing = sorted(set(script_codecs.values()) - set(grouped))
    if missing:
        raise SitePackageError(f"missing historical round-trip samples for authored codec(s): {missing}")
    return grouped


def _historical_html_samples_for_apex(
    db: Session,
    *,
    apex_domain_id: int,
    storage_factory: Callable[[], Any],
    limit: int,
) -> list[dict[str, str]]:
    try:
        storage = storage_factory()
    except Exception as exc:
        raise SitePackageError("artifact storage is unavailable for materialize round-trip samples") from exc
    if storage is None:
        raise SitePackageError("artifact storage is unavailable for materialize round-trip samples")

    rows = (
        db.query(GetCapture, Url, Artifact, ContentTypeCode.name)
        .join(Url, Url.id == GetCapture.url_id)
        .join(FullDomain, FullDomain.id == Url.full_domain_id)
        .join(Artifact, Artifact.id == GetCapture.artifact_id)
        .outerjoin(ContentTypeCode, ContentTypeCode.id == GetCapture.content_type_code)
        .filter(
            FullDomain.apex_domain_id == apex_domain_id,
            GetCapture.is_deleted.is_(False),
            GetCapture.http_status >= 200,
            GetCapture.http_status < 300,
            GetCapture.artifact_id.isnot(None),
            Artifact.is_deleted.is_(False),
        )
        .order_by(GetCapture.id.asc())
        .limit(max(limit * 3, limit, 1))
        .all()
    )
    samples: list[dict[str, str]] = []
    for capture, url, artifact, content_type in rows:
        if content_type and not _is_html_content_type(str(content_type)):
            continue
        try:
            raw = storage.get_bytes(artifact.storage_path)
        except FileNotFoundError:
            continue
        html, ok, _error = _decode_with_charset_detection(raw, content_type=str(content_type or "text/html"))
        if not ok or html is None or not html.strip():
            continue
        samples.append({"url": capture.final_url or url.original_url, "html": html})
        if len(samples) >= limit:
            break
    return samples


def _script_codec_names(*, scripts: list[str], codecs: list[str]) -> dict[str, str]:
    codec_names = {Path(str(codec)).name for codec in codecs}
    out: dict[str, str] = {}
    for script in scripts:
        path = Path(str(script))
        if path.suffix != ".py" or not path.stem.isdigit():
            raise SitePackageError(f"crawler script must be numbered N.py: {script}")
        codec_name = f"{path.stem}.codec.html"
        if codec_name not in codec_names:
            raise SitePackageError(f"missing authored codec for numbered crawler: {codec_name}")
        out[str(path.expanduser().resolve(strict=False))] = codec_name
    return out


def _route_samples_to_codecs(
    samples: list[dict[str, str]],
    *,
    script_codecs: dict[str, str],
    router_path: str,
) -> dict[str, list[dict[str, str]]]:
    try:
        router = load_script_module(router_path)
    except Exception as exc:
        raise SitePackageError("cannot load authored router for round-trip sample assignment") from exc
    route_url = getattr(router, "route_url", None)
    if not callable(route_url):
        raise SitePackageError("authored router must define route_url(url)")

    grouped: dict[str, list[dict[str, str]]] = {}
    for sample in samples:
        url = sample.get("url")
        if not isinstance(url, str) or not url.strip():
            raise SitePackageError("historical round-trip sample is missing url for router assignment")
        try:
            routed = route_url(url)
        except Exception as exc:
            raise SitePackageError(f"authored router failed for historical sample url: {url}") from exc
        if not isinstance(routed, str) or not routed.strip():
            raise SitePackageError(f"authored router did not route historical sample url: {url}")
        routed_path = Path(routed).expanduser()
        router_dir = Path(router_path).expanduser().resolve(strict=False).parent
        resolved = routed_path.resolve(strict=False) if routed_path.is_absolute() else (router_dir / routed_path).resolve(strict=False)
        codec_name = script_codecs.get(str(resolved))
        if codec_name is None:
            raise SitePackageError(f"authored router selected a non-authored crawler for historical sample url: {url}")
        grouped.setdefault(codec_name, []).append(sample)
    return grouped


def _is_html_content_type(content_type: str) -> bool:
    head = content_type.split(";", 1)[0].strip().lower()
    return head in {"text/html", "application/xhtml+xml"}


def _pending_site_ai_package(db: Session, *, apex_domain_id: int) -> SiteAiPackage | None:
    return (
        db.query(SiteAiPackage)
        .filter(
            SiteAiPackage.apex_domain_id == apex_domain_id,
            SiteAiPackage.status.in_(("staging", "candidate", "frozen")),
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
