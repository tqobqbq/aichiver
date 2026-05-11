from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from webarchiver.db.models import GeneratedScriptRun

SECRET_LINEAGE_KEY_MARKERS = ("api_key", "secret", "token", "password")


def record_generated_script_run(
    db: Session,
    *,
    script_id: int,
    samples: list[dict],
    profile: dict,
    generation: dict,
    evaluation: dict,
    registration: dict,
    provider: str,
    pipeline_stage: str,
    acceptance: dict | None,
    lineage: dict,
) -> GeneratedScriptRun:
    public_lineage = _public_lineage(lineage)
    run = GeneratedScriptRun(
        script_id=script_id,
        provider=provider,
        pipeline_stage=pipeline_stage,
        status=str(generation.get("status") or "generated"),
        model=_optional_str(public_lineage.get("model")),
        provider_id=_optional_str(public_lineage.get("provider_id")),
        provider_name=_optional_str(public_lineage.get("provider_name")),
        base_url=_optional_str(public_lineage.get("base_url")),
        wire_api=_optional_str(public_lineage.get("wire_api")),
        acceptance_status=_optional_str((acceptance or {}).get("status")),
        acceptance_reason=_optional_str((acceptance or {}).get("reason")),
        samples_json=samples,
        profile_json=profile,
        generation_json=generation,
        evaluation_json=evaluation,
        registration_json=registration,
        lineage_json=public_lineage,
    )
    db.add(run)
    db.flush()
    return run


def serialize_generated_script_run(run: GeneratedScriptRun) -> dict[str, object]:
    return {
        "id": run.id,
        "script_id": run.script_id,
        "provider": run.provider,
        "pipeline_stage": run.pipeline_stage,
        "status": run.status,
        "model": run.model,
        "provider_id": run.provider_id,
        "provider_name": run.provider_name,
        "base_url": run.base_url,
        "wire_api": run.wire_api,
        "acceptance": {
            "status": run.acceptance_status,
            "reason": run.acceptance_reason,
        },
        "samples": run.samples_json,
        "profile": run.profile_json,
        "generation": run.generation_json,
        "evaluation": run.evaluation_json,
        "registration": run.registration_json,
        "lineage": run.lineage_json,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }


class GeneratedScriptRunService:
    def get_generated_script_run(self, db: Session, run_id: int) -> dict[str, object] | None:
        run = db.query(GeneratedScriptRun).filter(GeneratedScriptRun.id == run_id).one_or_none()
        if run is None:
            return None
        return serialize_generated_script_run(run)


def _public_lineage(lineage: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in lineage.items()
        if not any(marker in key.lower() for marker in SECRET_LINEAGE_KEY_MARKERS)
    }


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
