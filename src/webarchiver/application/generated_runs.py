from __future__ import annotations

from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from webarchiver.db.models import GeneratedScriptRun, GeneratedScriptRunBenchmark, GeneratedScriptRunPrompt
from webarchiver.extract.schemas import ExtractionSchema

SECRET_LINEAGE_KEY_MARKERS = ("api_key", "secret", "token", "password")


def record_generated_script_run(
    db: Session,
    *,
    script_id: int,
    samples: list[dict],
    sample_summaries: list[dict] | None = None,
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
        sample_summaries_json=sample_summaries,
        profile_json=profile,
        generation_json=generation,
        evaluation_json=evaluation,
        registration_json=registration,
        lineage_json=public_lineage,
    )
    db.add(run)
    db.flush()
    _record_benchmark_rows(db, run_id=run.id, evaluation=evaluation)
    _record_prompt_rows(db, run_id=run.id, profile=profile, generation=generation, sample_summaries=sample_summaries)
    db.flush()
    return run


def serialize_generated_script_run(
    run: GeneratedScriptRun,
    *,
    benchmarks: list[GeneratedScriptRunBenchmark] | None = None,
    prompts: list[GeneratedScriptRunPrompt] | None = None,
) -> dict[str, object]:
    site_structure_summary = _serialize_site_structure_summary(getattr(run, "samples_json", None))
    benchmark_score_summary = _serialize_benchmark_score_summary(
        run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    )
    payload = {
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
        "benchmarks": [serialize_generated_script_benchmark(row) for row in benchmarks or []],
        "prompts": [serialize_generated_script_prompt(row) for row in prompts or []],
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }
    if site_structure_summary is not None:
        payload["site_structure_summary"] = site_structure_summary
    if benchmark_score_summary is not None:
        payload["benchmark_score_summary"] = benchmark_score_summary
    sample_summaries = getattr(run, "sample_summaries_json", None)
    if sample_summaries is not None:
        payload["sample_summaries"] = sample_summaries
    return payload


def serialize_generated_script_run_summary(run: GeneratedScriptRun) -> dict[str, object]:
    generation = run.generation_json if isinstance(run.generation_json, dict) else {}
    evaluation = run.evaluation_json if isinstance(run.evaluation_json, dict) else {}
    payload = {
        "id": run.id,
        "script_id": run.script_id,
        "provider": run.provider,
        "pipeline_stage": run.pipeline_stage,
        "status": run.status,
        "model": run.model,
        "provider_id": run.provider_id,
        "provider_name": run.provider_name,
        "wire_api": run.wire_api,
        "acceptance": {
            "status": run.acceptance_status,
            "reason": run.acceptance_reason,
        },
        "script_name": generation.get("script_name"),
        "script_path": generation.get("script_path"),
        "extraction_schema_summary": _serialize_extraction_schema_summary(generation),
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }
    site_structure_summary = _serialize_site_structure_summary(getattr(run, "samples_json", None))
    if site_structure_summary is not None:
        payload["site_structure_summary"] = site_structure_summary
    benchmark_score_summary = _serialize_benchmark_score_summary(evaluation)
    if benchmark_score_summary is not None:
        payload["benchmark_score_summary"] = benchmark_score_summary
    return payload


def serialize_generated_script_benchmark(row: GeneratedScriptRunBenchmark) -> dict[str, object]:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "trial_index": row.trial_index,
        "url": row.url,
        "success": row.success,
        "capture_kind": row.capture_kind,
        "capture_id": row.capture_id,
        "error_kind": row.error_kind,
        "error": row.error,
        "result": row.result_json,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def serialize_generated_script_prompt(row: GeneratedScriptRunPrompt) -> dict[str, object]:
    return {
        "id": row.id,
        "run_id": row.run_id,
        "stage": row.stage,
        "prompt_key": row.prompt_key,
        "prompt_version": row.prompt_version,
        "schema_name": row.schema_name,
        "instructions": row.instructions,
        "response_schema": row.response_schema_json,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


class GeneratedScriptRunService:
    def list_generated_script_runs(self, db: Session, *, limit: int = 20) -> dict[str, object]:
        rows = db.query(GeneratedScriptRun).order_by(GeneratedScriptRun.id.desc()).limit(limit).all()
        return {"runs": [serialize_generated_script_run_summary(row) for row in rows]}

    def get_generated_script_run(self, db: Session, run_id: int) -> dict[str, object] | None:
        run = db.query(GeneratedScriptRun).filter(GeneratedScriptRun.id == run_id).one_or_none()
        if run is None:
            return None
        benchmarks = (
            db.query(GeneratedScriptRunBenchmark)
            .filter(GeneratedScriptRunBenchmark.run_id == run_id)
            .order_by(GeneratedScriptRunBenchmark.trial_index)
            .all()
        )
        prompts = (
            db.query(GeneratedScriptRunPrompt)
            .filter(GeneratedScriptRunPrompt.run_id == run_id)
            .order_by(GeneratedScriptRunPrompt.stage)
            .all()
        )
        return serialize_generated_script_run(run, benchmarks=benchmarks, prompts=prompts)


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


def _serialize_extraction_schema_summary(generation: dict[str, object]) -> dict[str, object] | None:
    schema_payload = _generation_extraction_schema_payload(generation)
    if schema_payload is None:
        return None
    try:
        schema = ExtractionSchema.model_validate(schema_payload)
    except ValidationError:
        return None
    return {
        "record_type": schema.record_type,
        "field_count": len(schema.fields),
        "key_fields": list(schema.key_fields),
        "required_fields": [field.name for field in schema.fields if field.required],
    }


def _generation_extraction_schema_payload(generation: dict[str, object]) -> dict[str, object] | None:
    plan = generation.get("generation_plan")
    if isinstance(plan, dict) and isinstance(plan.get("extraction_schema"), dict):
        return plan["extraction_schema"]
    schema_payload = generation.get("extraction_schema")
    if isinstance(schema_payload, dict):
        return schema_payload
    return None


def _serialize_site_structure_summary(samples: object) -> dict[str, object] | None:
    structures = _site_structure_payloads(samples)
    if not structures:
        return None

    sources = sorted({str(item.get("source")) for item in structures if item.get("source")})
    schema_versions = sorted({str(item.get("schema_version")) for item in structures if item.get("schema_version")})
    dom_payloads = [item.get("dom") for item in structures if isinstance(item.get("dom"), dict)]
    content_hints = [
        item.get("content_hints") for item in structures if isinstance(item.get("content_hints"), dict)
    ]
    return {
        "sample_count": len(structures),
        "sources": sources,
        "schema_versions": schema_versions,
        "dom": {
            "max_depth": max((_int_field(dom, "max_depth") for dom in dom_payloads), default=0),
            "link_count": sum(_int_field(dom, "link_count") for dom in dom_payloads),
            "image_count": sum(_int_field(dom, "image_count") for dom in dom_payloads),
            "form_count": sum(_int_field(dom, "form_count") for dom in dom_payloads),
        },
        "repeated_block_count": sum(_repeated_block_count(item) for item in structures),
        "has_pagination": any(_has_pagination(item) for item in structures),
        "has_auth_wall": any(_has_auth_wall(item) for item in structures),
        "content_hints": {
            "has_article": any(bool(item.get("has_article")) for item in content_hints),
            "has_time": any(bool(item.get("has_time")) for item in content_hints),
        },
    }


def _serialize_benchmark_score_summary(evaluation: dict[str, object]) -> dict[str, object] | None:
    score = evaluation.get("benchmark_score")
    if not isinstance(score, dict):
        return None
    summary: dict[str, object] = {}
    for field in ("total", "passed", "failed", "status", "reason"):
        if field in score:
            summary[field] = score[field]
    return summary or None


def _site_structure_payloads(samples: object) -> list[dict[str, object]]:
    if not isinstance(samples, list):
        return []
    payloads: list[dict[str, object]] = []
    for sample in samples:
        if not isinstance(sample, dict):
            continue
        site_structure = sample.get("site_structure")
        if isinstance(site_structure, dict):
            payloads.append(site_structure)
    return payloads


def _int_field(payload: object, field: str) -> int:
    if not isinstance(payload, dict):
        return 0
    value = payload.get(field)
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _repeated_block_count(site_structure: dict[str, object]) -> int:
    repeated_blocks = site_structure.get("repeated_blocks")
    return len(repeated_blocks) if isinstance(repeated_blocks, list) else 0


def _has_pagination(site_structure: dict[str, object]) -> bool:
    pagination = site_structure.get("pagination")
    return isinstance(pagination, dict) and bool(pagination.get("has_next_link"))


def _has_auth_wall(site_structure: dict[str, object]) -> bool:
    auth_wall = site_structure.get("auth_wall")
    if not isinstance(auth_wall, dict):
        return False
    risk_flags = auth_wall.get("risk_flags")
    return bool(auth_wall.get("password_field") or auth_wall.get("login_text") or risk_flags)


def _record_benchmark_rows(db: Session, *, run_id: int, evaluation: dict) -> None:
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list):
        return
    for index, trial_result in enumerate(trial_results):
        if not isinstance(trial_result, dict):
            continue
        result_payload = trial_result.get("result")
        result_dict = result_payload if isinstance(result_payload, dict) else {}
        row = GeneratedScriptRunBenchmark(
            run_id=run_id,
            trial_index=index,
            url=str(trial_result.get("url") or ""),
            success=bool(trial_result.get("success")),
            capture_kind=_optional_str(result_dict.get("capture_kind") or trial_result.get("capture_kind")),
            capture_id=_optional_int(result_dict.get("capture_id") or trial_result.get("capture_id")),
            error_kind=_optional_str(trial_result.get("error_kind")),
            error=_optional_str(trial_result.get("error")),
            result_json=trial_result,
        )
        db.add(row)


def _record_prompt_rows(
    db: Session,
    *,
    run_id: int,
    profile: dict,
    generation: dict,
    sample_summaries: list[dict] | None = None,
) -> None:
    seen: set[tuple[str, str, str, str]] = set()
    for payload in (profile, generation, *(sample_summaries or [])):
        prompt = payload.get("prompt") if isinstance(payload, dict) else None
        if not isinstance(prompt, dict):
            continue
        prompt_identity = (
            str(prompt.get("stage") or payload.get("stage") or ""),
            str(prompt.get("key") or ""),
            str(prompt.get("version") or ""),
            str(prompt.get("schema_name") or ""),
        )
        if prompt_identity in seen:
            continue
        seen.add(prompt_identity)
        row = GeneratedScriptRunPrompt(
            run_id=run_id,
            stage=prompt_identity[0],
            prompt_key=prompt_identity[1],
            prompt_version=prompt_identity[2],
            schema_name=prompt_identity[3],
            instructions=str(prompt.get("instructions") or ""),
            response_schema_json=prompt.get("response_schema") if isinstance(prompt.get("response_schema"), dict) else None,
        )
        db.add(row)


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
