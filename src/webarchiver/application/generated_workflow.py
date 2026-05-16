from __future__ import annotations

from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.ai.domain_analysis import analyze_domain
from webarchiver.ai.script_generator import generate_script
from webarchiver.ai.providers.claude import ClaudeProvider
from webarchiver.ai.site_structure import build_site_structure
from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.generated_benchmarks import (
    GeneratedScriptBenchmarkDatasetService,
    score_evaluation_against_benchmark_cases,
)
from webarchiver.application.generated_runs import record_generated_script_run
from webarchiver.router_admin import get_router_map
from webarchiver.application.script_generation import generate_script_file
from webarchiver.application.script_generation import register_generated_script


class GeneratedScriptWorkflow:
    def __init__(
        self,
        *,
        provider: Any | None = None,
        archive_service: ArchiveService | None = None,
        analyze_domain_fn: Callable[[Any, list[dict]], dict] = analyze_domain,
        generate_script_fn: Callable[[Any, dict, list[dict]], dict] = generate_script,
        generate_script_from_plan_fn: Callable[[dict], dict] | None = None,
        register_generated_script_fn: Callable[[Session, str], Any] = register_generated_script,
        record_generated_run_fn: Callable[..., Any] = record_generated_script_run,
        get_router_map_fn: Callable[[], dict[str, str]] = get_router_map,
        benchmark_dataset_service: GeneratedScriptBenchmarkDatasetService | None = None,
    ) -> None:
        self.provider = provider or ClaudeProvider()
        self.archive_service = archive_service or ArchiveService()
        self._analyze_domain = analyze_domain_fn
        self._generate_script = generate_script_fn
        self._generate_script_from_plan = generate_script_from_plan_fn or _generate_script_from_plan
        self._register_generated_script = register_generated_script_fn
        self._record_generated_run = record_generated_run_fn
        self._get_router_map = get_router_map_fn
        self.benchmark_dataset_service = benchmark_dataset_service or GeneratedScriptBenchmarkDatasetService()

    def create_and_optionally_trial(
        self,
        db: Session,
        *,
        samples: list[dict],
        suggested_script_name: str | None = None,
        apex_domain: str | None = None,
        trial_urls: list[str] | None = None,
        benchmark_dataset_id: int | None = None,
        summarize_samples: bool = False,
        use_generated_spec: bool = False,
    ) -> dict[str, object]:
        samples = _validate_samples(samples)
        model_samples = _samples_with_site_structure(samples)
        sample_summaries = _summarize_samples(self.provider, model_samples) if summarize_samples else []
        model_samples = _samples_with_summaries(model_samples, sample_summaries) if sample_summaries else model_samples
        profile = self._analyze_domain(self.provider, model_samples)
        if suggested_script_name:
            profile["suggested_script_name"] = suggested_script_name
        generated_spec_payload: dict[str, object] | None = None
        if use_generated_spec:
            generate_spec = getattr(self.provider, "generate_spec", None)
            if not callable(generate_spec):
                raise ValueError("provider must implement generate_spec when use_generated_spec is true")
            generated_spec_payload = generate_spec(profile=profile, samples=model_samples)
            compiled_plan = generated_spec_payload.get("compiled_script_plan")
            if not isinstance(compiled_plan, dict):
                raise ValueError("generated spec payload must include compiled_script_plan")
            generation = self._generate_script_from_plan(compiled_plan)
            generation = {
                "stage": "generate",
                "source_stage": "generate_spec",
                "generated_spec": generated_spec_payload.get("generated_spec"),
                "generated_spec_review_summary": generated_spec_payload.get("review_summary"),
                "compiled_script_plan": compiled_plan,
                **generation,
            }
        else:
            generation = self._generate_script(self.provider, profile, model_samples)
        script = self._register_generated_script(db, generation["script_path"])
        effective_trial_urls = trial_urls
        benchmark_cases: list[dict[str, object]] = []
        if effective_trial_urls is None and benchmark_dataset_id is not None:
            benchmark_cases = self.benchmark_dataset_service.get_dataset_cases(db, dataset_id=benchmark_dataset_id)
            effective_trial_urls = [str(case["url"]) for case in benchmark_cases]
        evaluation = self.provider.evaluate(
            archive_service=self.archive_service,
            db=db,
            script_id=script.id,
            trial_urls=effective_trial_urls,
        )
        if benchmark_cases and isinstance(evaluation, dict):
            evaluation = score_evaluation_against_benchmark_cases(evaluation, benchmark_cases)
        if benchmark_dataset_id is not None and isinstance(evaluation, dict):
            evaluation["benchmark_dataset_id"] = benchmark_dataset_id
            evaluation["benchmark_trial_urls"] = effective_trial_urls or []
        router_map = self._get_router_map()
        acceptance = evaluation.get("acceptance") if isinstance(evaluation, dict) else None
        lineage = {}
        for sample_summary in sample_summaries:
            if isinstance(sample_summary, dict) and isinstance(sample_summary.get("lineage"), dict):
                lineage.update(sample_summary["lineage"])
        if isinstance(profile, dict) and isinstance(profile.get("lineage"), dict):
            lineage.update(profile["lineage"])
        if isinstance(generation, dict) and isinstance(generation.get("lineage"), dict):
            lineage.update(generation["lineage"])
        if isinstance(generated_spec_payload, dict) and isinstance(generated_spec_payload.get("lineage"), dict):
            lineage.update(generated_spec_payload["lineage"])
        provider_name = _select_provider_name(
            self.provider,
            evaluation=evaluation,
            generation=generation,
            profile=profile,
            sample_summaries=sample_summaries,
        )
        registration = {
            "script_id": script.id,
            "status": script.status.value,
            "router_registered": bool(apex_domain and router_map.get(apex_domain)),
            "router_target": router_map.get(apex_domain) if apex_domain else None,
        }
        runtime_capability_evidence = _runtime_capability_evidence(generation)
        if runtime_capability_evidence and isinstance(generation, dict):
            generation = dict(generation)
            generation["runtime_capability_evidence"] = runtime_capability_evidence
        result = {
            "profile": profile,
            "generation": generation,
            "sample_summaries": sample_summaries,
            "evaluation": evaluation,
            "registration": registration,
            "provider": provider_name,
            "pipeline_stage": "evaluate",
            "acceptance": acceptance,
            "lineage": lineage,
            "runtime_capability_evidence": runtime_capability_evidence,
            "benchmark_dataset_id": benchmark_dataset_id,
            "script_id": script.id,
            "script_path": generation["script_path"],
            "script_name": generation["script_name"],
            "status": script.status.value,
        }
        if generated_spec_payload is not None:
            result["generated_spec"] = generated_spec_payload.get("generated_spec")
            result["generated_spec_review_summary"] = generated_spec_payload.get("review_summary")
            result["generated_spec_comparable"] = generated_spec_payload.get("comparable_spec")
        run_kwargs = {
            "script_id": script.id,
            "samples": model_samples,
            "profile": profile,
            "generation": generation,
            "evaluation": evaluation,
            "registration": registration,
            "provider": provider_name,
            "pipeline_stage": "evaluate",
            "acceptance": acceptance,
            "lineage": lineage,
        }
        if sample_summaries:
            run_kwargs["sample_summaries"] = sample_summaries
        run = self._record_generated_run(db, **run_kwargs)
        result["run_id"] = run.id
        return result


def _summarize_samples(provider: Any, samples: list[dict]) -> list[dict]:
    return [provider.summarize_page(_sample_snapshot(sample)) for sample in samples]


def _validate_samples(samples: list[dict]) -> list[dict]:
    if not samples:
        raise ValueError("samples must include at least one sample")
    normalized: list[dict] = []
    for sample in samples:
        if not isinstance(sample, dict):
            raise ValueError("samples must contain objects")
        raw_url = sample.get("url")
        if raw_url is None:
            raise ValueError("samples must include non-empty url values")
        if not isinstance(raw_url, str):
            raise ValueError("samples must include string url values")
        url = raw_url.strip()
        if not url:
            raise ValueError("samples must include non-empty url values")
        normalized_sample = dict(sample)
        normalized_sample["url"] = url
        normalized.append(normalized_sample)
    return normalized


def _samples_with_summaries(samples: list[dict], sample_summaries: list[dict]) -> list[dict]:
    enriched_samples: list[dict] = []
    for sample, sample_summary in zip(samples, sample_summaries):
        enriched = _sample_snapshot(sample)
        compact_summary = _compact_sample_summary(sample_summary)
        if compact_summary:
            enriched["ai_summary"] = compact_summary
        enriched_samples.append(enriched)
    return enriched_samples


def _samples_with_site_structure(samples: list[dict]) -> list[dict]:
    enriched_samples: list[dict] = []
    for sample in samples:
        enriched = _sample_snapshot(sample)
        site_structure = build_site_structure(enriched)
        if site_structure is not None:
            enriched["site_structure"] = site_structure
        enriched_samples.append(enriched)
    return enriched_samples


def _compact_sample_summary(sample_summary: dict) -> dict[str, object]:
    summary_fields = ("summary", "content_type", "language", "topics", "risk_flags", "confidence")
    return {field: sample_summary[field] for field in summary_fields if field in sample_summary}


def _sample_snapshot(sample: object) -> dict:
    if isinstance(sample, dict):
        return dict(sample)
    return {"value": sample}


def _select_provider_name(
    provider: Any,
    *,
    evaluation: object,
    generation: object,
    profile: object,
    sample_summaries: list[dict],
) -> str:
    for payload in (evaluation, generation, profile, *sample_summaries):
        if isinstance(payload, dict) and payload.get("provider"):
            return str(payload["provider"])
    return type(provider).__name__


def _runtime_capability_evidence(generation: object) -> dict[str, object]:
    if not isinstance(generation, dict):
        return {}
    candidates = [generation.get("capability_policy")]
    compiled_plan = generation.get("compiled_script_plan")
    if isinstance(compiled_plan, dict):
        template_hints = compiled_plan.get("template_hints")
        if isinstance(template_hints, dict):
            candidates.append(template_hints.get("capability_policy"))
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        evidence = {
            key: candidate[key]
            for key in (
                "runtime_policy_version",
                "runtime_capabilities",
                "non_runtime_capabilities",
                "runtime_capability_mapping",
                "runtime_capability_decision",
            )
            if key in candidate
        }
        if evidence:
            return evidence
    return {}


def _generate_script_from_plan(plan: dict) -> dict:
    script_path = generate_script_file(
        name=str(plan["script_name"]),
        module_capture_transport=str(plan["transport"]),
        script_tables=[str(item) for item in plan.get("script_tables", [])],
        extra_logic=dict(plan.get("template_hints") or {}),
    )
    return {
        "script_name": str(plan["script_name"]),
        "script_path": script_path,
    }
