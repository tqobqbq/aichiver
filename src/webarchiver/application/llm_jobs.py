from __future__ import annotations

from datetime import datetime, timedelta, timezone
import difflib
import json
import os
from pathlib import Path
import tempfile
from typing import Callable
import uuid

from sqlalchemy.orm import Session

from webarchiver.application.console_files import (
    ConsoleFileService,
    FileTarget,
    console_file_service,
    sha256_text,
)
from webarchiver.application.script_doctor import build_script_doctor_report
from webarchiver.db.enums import LlmJobKind, LlmJobStatus
from webarchiver.db.models import LlmJob
from webarchiver.paths import scripts_root
from webarchiver.time import unix_seconds


STALE_AFTER = timedelta(minutes=15)
JobRunner = Callable[[str, str, str], str]


class LlmJobError(RuntimeError):
    pass


class LlmJobService:
    def __init__(
        self,
        *,
        files: ConsoleFileService = console_file_service,
        runner: JobRunner | None = None,
    ) -> None:
        self.files = files
        self.runner = runner or _run_llm_rewrite

    def submit(
        self,
        db: Session,
        *,
        target: str,
        instruction: str,
        submitted_by: str | None = None,
    ) -> dict[str, object]:
        source = self.files.read(target)
        if source["llm_editable"] is not True:
            raise LlmJobError("target does not allow LLM edits")
        instruction = instruction.strip()
        if not instruction:
            raise LlmJobError("instruction is required")
        job = LlmJob(
            kind=LlmJobKind.REWRITE,
            status=LlmJobStatus.QUEUED,
            instruction=instruction[:20_000],
            submitted_by=(submitted_by or "operator")[:120],
            result_json={
                "profile": "operator-file-rewrite-v1",
                "target": target,
                "base_digest": source["sha256"],
                "lifecycle": {"submitted_at": _unix_now()},
            },
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        return self.serialize(job)

    def list(self, db: Session, *, before_id: int | None = None, limit: int = 50) -> dict[str, object]:
        query = db.query(LlmJob)
        if before_id is not None:
            query = query.filter(LlmJob.id < before_id)
        rows = query.order_by(LlmJob.id.desc()).limit(limit + 1).all()
        page = rows[:limit]
        return {
            "items": [self.serialize(row) for row in page],
            "has_more": len(rows) > limit,
            "next_cursor": page[-1].id if len(rows) > limit and page else None,
        }

    def detail(self, db: Session, job_id: int) -> dict[str, object]:
        return self.serialize(self._get(db, job_id))

    def artifact(self, db: Session, job_id: int, name: str) -> dict[str, object]:
        if name not in {"diff", "candidate"}:
            raise LlmJobError("artifact must be diff or candidate")
        job = self._get(db, job_id)
        envelope = dict(job.result_json or {})
        key = "diff_file" if name == "diff" else "draft_file"
        relative = str(envelope.get(key) or "")
        if not relative:
            raise LookupError("job artifact not found")
        root = scripts_root().resolve(strict=False)
        path = (root / relative).resolve(strict=True)
        draft_root = (root / ".operator_drafts" / str(job.id)).resolve(strict=False)
        if draft_root not in path.parents or path.is_symlink() or not path.is_file():
            raise LlmJobError("job artifact path is invalid")
        return {"job_id": job.id, "name": name, "content": path.read_text(encoding="utf-8")}

    def run(self, db: Session, job_id: int | None = None) -> dict[str, object] | None:
        self.recover_stale(db)
        query = db.query(LlmJob).filter(LlmJob.status == LlmJobStatus.QUEUED)
        if job_id is not None:
            query = query.filter(LlmJob.id == job_id)
        job = query.order_by(LlmJob.id.asc()).with_for_update(skip_locked=True).first()
        if job is None:
            return None
        token = uuid.uuid4().hex
        job.status = LlmJobStatus.RUNNING
        job.worker_token = token
        job.started_at = _utcnow()
        job.finished_at = None
        job.error = None
        envelope = dict(job.result_json or {})
        envelope["lifecycle"] = {**dict(envelope.get("lifecycle") or {}), "started_at": _unix_now()}
        job.result_json = envelope
        db.commit()

        try:
            source = self.files.read(str(envelope["target"]))
            if source["sha256"] != envelope.get("base_digest"):
                raise LlmJobError("target changed before the job started")
            candidate = self.runner(str(envelope["target"]), str(source["content"]), str(job.instruction or ""))
            target = self.files.resolve(str(envelope["target"]), must_exist=False)
            diff = self.files.diff(target.key, candidate=candidate)
            draft_file, diff_file = self._write_draft(
                job.id,
                candidate,
                str(diff["unified_diff"]),
                suffix=target.path.suffix,
            )
            envelope = {
                **envelope,
                "candidate_digest": sha256_text(candidate),
                "draft_file": draft_file,
                "diff_file": diff_file,
                "diff_summary": _diff_summary(str(source["content"]), candidate),
            }
            validation, trial = self._validate_draft(
                target=target,
                candidate=candidate,
                draft_file=draft_file,
            )
            envelope = {
                **envelope,
                "validation": validation,
                "trial": trial,
                "lifecycle": {
                    **dict(envelope.get("lifecycle") or {}),
                    "completed_at": _unix_now(),
                },
            }
            job.status = LlmJobStatus.COMPLETED
            job.result_json = envelope
            job.finished_at = _utcnow()
            db.commit()
        except Exception as exc:
            job.status = LlmJobStatus.FAILED
            job.error = f"{type(exc).__name__}: {exc}"[:4000]
            job.finished_at = _utcnow()
            envelope = {
                **envelope,
                "lifecycle": {
                    **dict(envelope.get("lifecycle") or {}),
                    "failed_at": _unix_now(),
                    "failure_type": type(exc).__name__,
                },
            }
            job.result_json = envelope
            db.commit()
        return self.serialize(job)

    def apply(self, db: Session, job_id: int) -> dict[str, object]:
        job = self._locked(db, job_id)
        if job.status != LlmJobStatus.COMPLETED:
            raise LlmJobError("only a completed job can be applied")
        envelope = dict(job.result_json or {})
        lifecycle = dict(envelope.get("lifecycle") or {})
        if lifecycle.get("decision") is not None:
            raise LlmJobError("job already has a human decision")
        candidate = self._read_draft(str(envelope.get("draft_file") or ""))
        saved = self.files.save(
            str(envelope.get("target") or ""),
            content=candidate,
            base_digest=str(envelope.get("base_digest") or ""),
        )
        envelope["lifecycle"] = {
            **lifecycle,
            "decision": "applied",
            "applied_at": _unix_now(),
            "applied_digest": saved["sha256"],
        }
        job.result_json = envelope
        db.commit()
        return self.serialize(job)

    def reject(self, db: Session, job_id: int, *, note: str | None = None) -> dict[str, object]:
        job = self._locked(db, job_id)
        if job.status != LlmJobStatus.COMPLETED:
            raise LlmJobError("only a completed job can be rejected")
        envelope = dict(job.result_json or {})
        lifecycle = dict(envelope.get("lifecycle") or {})
        if lifecycle.get("decision") is not None:
            raise LlmJobError("job already has a human decision")
        envelope["lifecycle"] = {
            **lifecycle,
            "decision": "rejected",
            "rejected_at": _unix_now(),
            "review_note": (note or "")[:1000],
        }
        job.result_json = envelope
        db.commit()
        return self.serialize(job)

    def cancel(self, db: Session, job_id: int) -> dict[str, object]:
        job = self._locked(db, job_id)
        if job.status != LlmJobStatus.QUEUED:
            raise LlmJobError("only a queued job can be cancelled")
        job.status = LlmJobStatus.FAILED
        job.error = "cancelled_by_operator"
        job.finished_at = _utcnow()
        envelope = dict(job.result_json or {})
        envelope["lifecycle"] = {
            **dict(envelope.get("lifecycle") or {}),
            "cancelled_at": _unix_now(),
            "failure_type": "cancelled_by_operator",
        }
        job.result_json = envelope
        db.commit()
        return self.serialize(job)

    def retry(self, db: Session, job_id: int) -> dict[str, object]:
        job = self._locked(db, job_id)
        if job.status != LlmJobStatus.FAILED:
            raise LlmJobError("only a failed job can be retried")
        envelope = dict(job.result_json or {})
        lifecycle = dict(envelope.get("lifecycle") or {})
        lifecycle.pop("failed_at", None)
        lifecycle.pop("failure_type", None)
        lifecycle["retried_at"] = _unix_now()
        envelope["lifecycle"] = lifecycle
        for key in ("candidate_digest", "draft_file", "diff_file", "diff_summary", "validation", "trial"):
            envelope.pop(key, None)
        job.status = LlmJobStatus.QUEUED
        job.worker_token = None
        job.started_at = None
        job.finished_at = None
        job.error = None
        job.result_json = envelope
        db.commit()
        return self.serialize(job)

    def recover_stale(self, db: Session) -> int:
        cutoff = _utcnow() - STALE_AFTER
        rows = (
            db.query(LlmJob)
            .filter(LlmJob.status == LlmJobStatus.RUNNING, LlmJob.started_at < cutoff)
            .with_for_update(skip_locked=True)
            .all()
        )
        for job in rows:
            job.status = LlmJobStatus.QUEUED
            job.worker_token = None
            job.started_at = None
            envelope = dict(job.result_json or {})
            envelope["lifecycle"] = {
                **dict(envelope.get("lifecycle") or {}),
                "recovered_at": _unix_now(),
            }
            job.result_json = envelope
        if rows:
            db.commit()
        return len(rows)

    def serialize(self, job: LlmJob) -> dict[str, object]:
        return {
            "id": job.id,
            "kind": job.kind.value,
            "status": job.status.value,
            "instruction": job.instruction,
            "submitted_by": job.submitted_by,
            "created_at": unix_seconds(job.created_at),
            "updated_at": unix_seconds(job.updated_at),
            "started_at": unix_seconds(job.started_at),
            "finished_at": unix_seconds(job.finished_at),
            "result": job.result_json or {},
            "error": job.error,
        }

    def _validate_draft(
        self,
        *,
        target: FileTarget,
        candidate: str,
        draft_file: str,
    ) -> tuple[dict[str, object], dict[str, object]]:
        validation = self.files.validate(target, candidate)
        if target.kind != "domain":
            return validation, {"required": False, "status": "not-required"}

        candidate_path = scripts_root().resolve(strict=False) / draft_file
        doctor = build_script_doctor_report(str(candidate_path))
        validation = {
            **validation,
            "script_doctor": doctor,
        }
        if doctor.get("status") != "valid":
            issues = doctor.get("issues") or ["script contract validation failed"]
            raise LlmJobError("domain draft validation failed: " + "; ".join(map(str, issues)))

        from webarchiver.script_runtime.loader import load_script_module

        module = load_script_module(str(candidate_path))
        simulate_schema = getattr(module, "simulate_schema", None)
        if not callable(simulate_schema):
            raise LlmJobError("domain draft has no simulate_schema trial hook")
        result = simulate_schema(script_id=0)
        try:
            json.dumps(result)
            evidence = result
        except (TypeError, ValueError):
            evidence = repr(result)
        if isinstance(result, dict) and str(result.get("status") or "").casefold() in {
            "error",
            "failed",
            "invalid",
        }:
            raise LlmJobError(f"domain draft schema trial failed: {result.get('status')}")
        return validation, {
            "required": True,
            "status": "passed",
            "kind": "simulate_schema",
            "script_id": 0,
            "evidence": evidence,
        }

    def _write_draft(
        self,
        job_id: int,
        candidate: str,
        patch: str,
        *,
        suffix: str,
    ) -> tuple[str, str]:
        root = (scripts_root() / ".operator_drafts" / str(job_id)).resolve(strict=False)
        root.mkdir(parents=True, exist_ok=True)
        digest = sha256_text(candidate)
        candidate_path = root / f"{digest}.candidate{suffix}"
        diff_path = root / f"{digest}.diff"
        _write_new(candidate_path, candidate)
        _write_new(diff_path, patch)
        base = scripts_root().resolve(strict=False)
        return candidate_path.relative_to(base).as_posix(), diff_path.relative_to(base).as_posix()

    @staticmethod
    def _read_draft(relative: str) -> str:
        root = scripts_root().resolve(strict=False)
        path = (root / relative).resolve(strict=True)
        draft_root = (root / ".operator_drafts").resolve(strict=False)
        if draft_root not in path.parents or path.is_symlink() or not path.is_file():
            raise LlmJobError("job draft path is invalid")
        return path.read_text(encoding="utf-8")

    @staticmethod
    def _get(db: Session, job_id: int) -> LlmJob:
        job = db.get(LlmJob, job_id)
        if job is None:
            raise LookupError("LLM job not found")
        return job

    @staticmethod
    def _locked(db: Session, job_id: int) -> LlmJob:
        job = db.query(LlmJob).filter(LlmJob.id == job_id).with_for_update().one_or_none()
        if job is None:
            raise LookupError("LLM job not found")
        return job


def _run_llm_rewrite(target: str, source: str, instruction: str) -> str:
    from webarchiver.ai.cli_runtime import run_structured_cli, site_ai_agent_env

    schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {"content": {"type": "string"}},
        "required": ["content"],
    }
    prompt = (
        "Rewrite the following operator-managed file. Return the complete replacement text in the content field. "
        "Preserve unrelated behavior and do not use Markdown fences.\n\n"
        f"TARGET: {target}\nINSTRUCTION:\n{instruction}\n\nCURRENT FILE:\n{source}"
    )
    provider = (os.getenv("WEBARCHIVER_LLM_CLI_PROVIDER") or "codex").strip().lower()
    final, _session, _returncode = run_structured_cli(
        prompt=prompt,
        output_schema=schema,
        provider=provider,
        model=(os.getenv("WEBARCHIVER_CODEX_MODEL", "").strip() or None),
        env=site_ai_agent_env(),
        repo_root=Path(os.getenv("WEBARCHIVER_LLM_CLI_ROOT") or scripts_root().parent),
        sandbox="read-only",
        timeout=float(os.getenv("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS") or 300),
    )
    payload = json.loads(final)
    content = payload.get("content") if isinstance(payload, dict) else None
    if not isinstance(content, str):
        raise LlmJobError("LLM response did not contain replacement content")
    return content


def _write_new(path: Path, content: str) -> None:
    if path.exists():
        return
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _diff_summary(before: str, after: str) -> dict[str, int]:
    additions = deletions = 0
    for line in difflib.ndiff(before.splitlines(), after.splitlines()):
        additions += line.startswith("+ ")
        deletions += line.startswith("- ")
    return {"additions": additions, "deletions": deletions}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _unix_now() -> int:
    return int(_utcnow().timestamp())
llm_job_service = LlmJobService()
