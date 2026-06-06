from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.ai.domain_analysis import analyze_domain
from webarchiver.ai.script_generator import generate_script
from webarchiver.ai.providers.claude import ClaudeProvider
from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.generated_benchmarks import (
    normalize_benchmark_cases,
    score_evaluation_against_benchmark_cases,
)
from webarchiver.script_runtime.capabilities import RuntimeMode, decide_browser_escalation
from webarchiver.site_ai.script_generation import generate_script_file
from webarchiver.site_ai.script_generation import register_generated_script
from webarchiver.site_ai.template_tree.tool import induce_page_template


class GeneratedScriptWorkflow:
    def __init__(
        self,
        *,
        provider: Any | None = None,
        archive_service: ArchiveService | None = None,
        analyze_domain_fn: Callable[[Any, list[dict]], dict] = analyze_domain,
        generate_script_fn: Callable[[Any, dict, list[dict]], dict] = generate_script,
        generate_script_from_plan_fn: Callable[..., dict] | None = None,
        register_generated_script_fn: Callable[[Session, str], Any] = register_generated_script,
    ) -> None:
        self.provider = provider or ClaudeProvider()
        self.archive_service = archive_service or ArchiveService()
        self._analyze_domain = analyze_domain_fn
        self._generate_script = generate_script_fn
        self._generate_script_from_plan = generate_script_from_plan_fn or _generate_script_from_plan
        self._register_generated_script = register_generated_script_fn

    def create_and_optionally_trial(
        self,
        db: Session,
        *,
        samples: list[dict],
        suggested_script_name: str | None = None,
        apex_domain: str | None = None,
        trial_urls: list[str] | None = None,
        benchmark_cases: list[str | dict[str, Any]] | None = None,
        summarize_samples: bool = False,
        use_generated_spec: bool = False,
        max_repair_attempts: int = 0,
        max_evaluation_repair_cycles: int = 0,
        rewrite_context: dict[str, object] | None = None,
        site_ai_context: dict[str, object] | None = None,
        site_ai_tools: list[dict[str, object]] | None = None,
        site_ai_tool_executor: Any | None = None,
    ) -> dict[str, object]:
        if isinstance(max_repair_attempts, bool) or max_repair_attempts < 0:
            raise ValueError("max_repair_attempts must be >= 0")
        if isinstance(max_evaluation_repair_cycles, bool) or max_evaluation_repair_cycles < 0:
            raise ValueError("max_evaluation_repair_cycles must be >= 0")
        if rewrite_context is not None and not isinstance(rewrite_context, dict):
            raise ValueError("rewrite_context must be a dict")
        samples = _validate_samples(samples)
        model_samples = [_sample_snapshot(sample) for sample in samples]
        sample_summaries = _summarize_samples(self.provider, model_samples) if summarize_samples else []
        if sample_summaries:
            model_samples = _samples_with_summaries(model_samples, sample_summaries)
        profile = self._analyze_domain(self.provider, model_samples)
        if suggested_script_name:
            profile["suggested_script_name"] = suggested_script_name
        if isinstance(profile, dict):
            template_structure = _template_structure(samples)
            if template_structure is not None:
                profile["template_structure"] = template_structure
        generated_spec_payload: dict[str, object] | None = None
        if use_generated_spec:
            generated_spec_payload, generation = self._generate_from_generated_spec(
                profile=profile,
                model_samples=model_samples,
                max_repair_attempts=max_repair_attempts,
                rewrite_context=rewrite_context,
                site_ai_context=site_ai_context,
                site_ai_tools=site_ai_tools,
                site_ai_tool_executor=site_ai_tool_executor,
            )
            if _is_generation_refusal(generated_spec_payload):
                return _refusal_result(
                    profile=profile,
                    generation=generation,
                    generated_spec_payload=generated_spec_payload,
                    sample_summaries=sample_summaries,
                    provider_name=_select_provider_name(
                        self.provider,
                        evaluation={},
                        generation=generation,
                        profile=profile,
                        sample_summaries=sample_summaries,
                    ),
                )
        else:
            generation = self._generate_script(self.provider, profile, model_samples)
        generation = self._materialize_generation(generation)
        script = self._register_generated_script(db, generation["script_path"])
        effective_trial_urls = trial_urls
        normalized_benchmark_cases = normalize_benchmark_cases(benchmark_cases) if benchmark_cases is not None else []
        if effective_trial_urls is None and normalized_benchmark_cases:
            effective_trial_urls = [str(case["url"]) for case in normalized_benchmark_cases]
        evaluate_kwargs: dict[str, object] = {
            "archive_service": self.archive_service,
            "db": db,
            "script_id": script.id,
            "trial_urls": effective_trial_urls,
        }
        extraction_schema = _extraction_schema_for_evaluation(
            generation=generation,
            generated_spec_payload=generated_spec_payload,
        )
        if extraction_schema is not None:
            evaluate_kwargs["extraction_schema"] = extraction_schema
        evaluation = self.provider.evaluate(**evaluate_kwargs)
        if normalized_benchmark_cases and isinstance(evaluation, dict):
            evaluation = score_evaluation_against_benchmark_cases(evaluation, normalized_benchmark_cases)
            evaluation["benchmark_case_count"] = len(normalized_benchmark_cases)
            evaluation["benchmark_trial_urls"] = effective_trial_urls or []
        evaluation_repair_attempts: list[dict[str, object]] = []
        cumulative_evaluation_repair_feedback: list[dict[str, object]] = []
        if use_generated_spec and max_evaluation_repair_cycles > 0:
            for repair_cycle in range(1, max_evaluation_repair_cycles + 1):
                evaluation_repair_feedback = build_evaluation_repair_feedback(evaluation)
                if evaluation_repair_feedback is None:
                    break
                cumulative_evaluation_repair_feedback.append(evaluation_repair_feedback)
                generated_spec_payload, generation = self._generate_from_generated_spec(
                    profile=profile,
                    model_samples=model_samples,
                    max_repair_attempts=max_repair_attempts,
                    previous_evaluation_failures=list(cumulative_evaluation_repair_feedback),
                    rewrite_context=rewrite_context,
                    site_ai_context=site_ai_context,
                    site_ai_tools=site_ai_tools,
                    site_ai_tool_executor=site_ai_tool_executor,
                )
                if _is_generation_refusal(generated_spec_payload):
                    return _refusal_result(
                        profile=profile,
                        generation=generation,
                        generated_spec_payload=generated_spec_payload,
                        sample_summaries=sample_summaries,
                        provider_name=_select_provider_name(
                            self.provider,
                            evaluation=evaluation if isinstance(evaluation, dict) else {},
                            generation=generation,
                            profile=profile,
                            sample_summaries=sample_summaries,
                        ),
                    )
                script = self._register_generated_script(db, generation["script_path"])
                evaluate_kwargs = {
                    "archive_service": self.archive_service,
                    "db": db,
                    "script_id": script.id,
                    "trial_urls": effective_trial_urls,
                }
                extraction_schema = _extraction_schema_for_evaluation(
                    generation=generation,
                    generated_spec_payload=generated_spec_payload,
                )
                if extraction_schema is not None:
                    evaluate_kwargs["extraction_schema"] = extraction_schema
                evaluation = self.provider.evaluate(**evaluate_kwargs)
                if normalized_benchmark_cases and isinstance(evaluation, dict):
                    evaluation = score_evaluation_against_benchmark_cases(evaluation, normalized_benchmark_cases)
                    evaluation["benchmark_case_count"] = len(normalized_benchmark_cases)
                    evaluation["benchmark_trial_urls"] = effective_trial_urls or []
                evaluation_repair_attempts.append(
                    {
                        "attempt": repair_cycle,
                        "previous_feedback": evaluation_repair_feedback,
                        "script_id": script.id,
                        "script_name": generation["script_name"],
                        "acceptance": evaluation.get("acceptance") if isinstance(evaluation, dict) else None,
                    }
                )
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
        }
        runtime_capability_evidence = _runtime_capability_evidence(generation)
        if runtime_capability_evidence and isinstance(generation, dict):
            generation = dict(generation)
            generation["runtime_capability_evidence"] = runtime_capability_evidence
        browser_escalation_recommendation = _browser_escalation_recommendation(
            evaluation=evaluation,
            runtime_capability_evidence=runtime_capability_evidence,
        )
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
            "benchmark_case_count": len(normalized_benchmark_cases),
            "script_id": script.id,
            "script_path": generation["script_path"],
            "script_name": generation["script_name"],
            "status": script.status.value,
        }
        if browser_escalation_recommendation is not None:
            result["browser_escalation_recommendation"] = browser_escalation_recommendation
        if evaluation_repair_attempts:
            result["evaluation_repair_cycles_used"] = len(evaluation_repair_attempts)
            result["evaluation_repair_attempts"] = evaluation_repair_attempts
        evaluation_repair_feedback = build_evaluation_repair_feedback(evaluation)
        if evaluation_repair_feedback is not None:
            result["evaluation_repair_feedback"] = evaluation_repair_feedback
        if generated_spec_payload is not None:
            result["generated_spec"] = generated_spec_payload.get("generated_spec")
            result["generated_spec_review_summary"] = generated_spec_payload.get("review_summary")
            result["generated_spec_comparable"] = generated_spec_payload.get("comparable_spec")
            if generated_spec_payload.get("repair_attempts"):
                result["generated_spec_repair_attempts"] = generated_spec_payload["repair_attempts"]
                result["generated_spec_repair_attempts_used"] = generated_spec_payload.get(
                    "repair_attempts_used", len(generated_spec_payload["repair_attempts"])
                )
        generated_spec_repair_summary = _generated_spec_repair_summary(generated_spec_payload)
        if generated_spec_repair_summary is not None:
            result["generated_spec_repair_summary"] = generated_spec_repair_summary
        evaluation_repair_summary = _evaluation_repair_summary_for_attempts(evaluation_repair_attempts)
        if evaluation_repair_summary is not None:
            result["evaluation_repair_summary"] = evaluation_repair_summary
        browser_escalation_summary = _browser_escalation_summary(browser_escalation_recommendation)
        if browser_escalation_summary is not None:
            result["browser_escalation_summary"] = browser_escalation_summary
        return result

    def _generate_from_generated_spec(
        self,
        *,
        profile: dict,
        model_samples: list[dict],
        max_repair_attempts: int,
        previous_evaluation_failures: list[dict] | None = None,
        rewrite_context: dict[str, object] | None = None,
        site_ai_context: dict[str, object] | None = None,
        site_ai_tools: list[dict[str, object]] | None = None,
        site_ai_tool_executor: Any | None = None,
    ) -> tuple[dict[str, object], dict[str, object]]:
        generate_spec = getattr(self.provider, "generate_spec", None)
        if not callable(generate_spec):
            raise ValueError("provider must implement generate_spec when use_generated_spec is true")
        generate_spec_kwargs: dict[str, object] = {"profile": profile, "samples": model_samples}
        if max_repair_attempts:
            generate_spec_kwargs["max_repair_attempts"] = max_repair_attempts
        if previous_evaluation_failures:
            generate_spec_kwargs["previous_evaluation_failures"] = previous_evaluation_failures
        if rewrite_context:
            generate_spec_kwargs["rewrite_context"] = rewrite_context
        if site_ai_context:
            generate_spec_kwargs["site_ai_context"] = site_ai_context
        if site_ai_tools:
            generate_spec_kwargs["tools"] = site_ai_tools
            generate_spec_kwargs["tool_executor"] = site_ai_tool_executor
        generated_spec_payload = generate_spec(**generate_spec_kwargs)
        if _is_generation_refusal(generated_spec_payload):
            return generated_spec_payload, {
                "stage": "refuse_generation",
                "source_stage": "generate_spec",
                "status": "refused",
                "generated_spec": generated_spec_payload.get("generated_spec"),
                "generated_spec_review_summary": generated_spec_payload.get("review_summary"),
                "generated_spec_comparable": generated_spec_payload.get("comparable_spec"),
                "refusal": generated_spec_payload.get("refusal") or _refusal_from_generated_spec(generated_spec_payload),
            }
        compiled_plan = generated_spec_payload.get("compiled_script_plan")
        if not isinstance(compiled_plan, dict):
            raise ValueError("generated spec payload must include compiled_script_plan")
        generation = self._generate_script_from_plan(compiled_plan)
        return generated_spec_payload, {
            "stage": "generate",
            "source_stage": "generate_spec",
            "generated_spec": generated_spec_payload.get("generated_spec"),
            "generated_spec_review_summary": generated_spec_payload.get("review_summary"),
            "generated_spec_comparable": generated_spec_payload.get("comparable_spec"),
            "compiled_script_plan": compiled_plan,
            **generation,
        }

    def _materialize_generation(self, generation: dict[str, object]) -> dict[str, object]:
        if not isinstance(generation, dict):
            raise ValueError("generation must be a dict")
        if generation.get("script_path") and generation.get("script_name"):
            return generation
        plan = generation.get("generation_plan")
        if not isinstance(plan, dict):
            raise ValueError("generation must include script_path or generation_plan")
        materialized = self._generate_script_from_plan(plan)
        return {
            **generation,
            **materialized,
            "status": "generated",
        }


def _summarize_samples(
    provider: Any,
    samples: list[dict],
) -> list[dict]:
    summaries: list[dict] = []
    for sample in samples:
        summaries.append(provider.summarize_page(_sample_snapshot(sample)))
    return summaries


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


def _template_structure(samples: list[dict]) -> dict | None:
    """Induce the cross-page wrapper template once as the authoritative structure evidence.

    The LLM labels each field useful vs noise and names it; ``full_tree`` also carries
    the renderable artifact (``template``) + ``hbs`` so the package can render from it (§5/§6).
    """
    try:
        result = induce_page_template(samples, full_tree=True)
    except Exception:
        return None
    return result if result.get("status") == "ok" else None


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


def _is_generation_refusal(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    spec = payload.get("generated_spec")
    return payload.get("status") == "refused" or (
        isinstance(spec, dict) and spec.get("decision") == "refuse_generation"
    )


def _refusal_from_generated_spec(payload: dict[str, object]) -> dict[str, object]:
    spec = payload.get("generated_spec")
    if not isinstance(spec, dict):
        return {}
    return {
        "reason": spec.get("refusal_reason"),
        "recommended_action": spec.get("recommended_action"),
    }


def _refusal_result(
    *,
    profile: dict,
    generation: dict[str, object],
    generated_spec_payload: dict[str, object],
    sample_summaries: list[dict],
    provider_name: str,
) -> dict[str, object]:
    refusal = generation.get("refusal") if isinstance(generation.get("refusal"), dict) else None
    payload: dict[str, object] = {
        "profile": profile,
        "generation": generation,
        "sample_summaries": sample_summaries,
        "evaluation": {"stage": "skipped", "reason": "refuse_generation"},
        "registration": None,
        "provider": provider_name,
        "pipeline_stage": "refuse_generation",
        "acceptance": {"status": "refused", "reason": "llm_refused_generation"},
        "lineage": generated_spec_payload.get("lineage") if isinstance(generated_spec_payload.get("lineage"), dict) else {},
        "status": "refused",
        "generated_spec": generated_spec_payload.get("generated_spec"),
        "generated_spec_review_summary": generated_spec_payload.get("review_summary"),
        "generated_spec_comparable": generated_spec_payload.get("comparable_spec"),
        "refusal": refusal or _refusal_from_generated_spec(generated_spec_payload),
    }
    generated_spec_repair_summary = _generated_spec_repair_summary(generated_spec_payload)
    if generated_spec_repair_summary is not None:
        payload["generated_spec_repair_summary"] = generated_spec_repair_summary
    return payload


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
                "runtime_capability_decision",
            )
            if key in candidate
        }
        if evidence:
            return evidence
    return {}


def _generate_script_from_plan(plan: dict, *, output_dir: str | Path | None = None) -> dict:
    script_path = generate_script_file(
        name=str(plan["script_name"]),
        module_capture_transport=str(plan["transport"]),
        script_tables=[str(item) for item in plan.get("script_tables", [])],
        extra_logic=dict(plan.get("template_hints") or {}),
        output_dir=output_dir,
    )
    return {
        "script_name": str(plan["script_name"]),
        "script_path": script_path,
    }


def _extraction_schema_for_evaluation(
    *,
    generation: object,
    generated_spec_payload: dict | None,
) -> dict | None:
    """Return the extraction schema to feed into ``evaluate``.

    Prefer the compiled plan's ``template_hints.extraction_schema`` (which
    matches what the script will actually try to emit), falling back to the
    generated spec's ``extraction_spec`` payload. Returns ``None`` when no
    schema is available, allowing evaluation to run without schema validation.
    """

    if isinstance(generation, dict):
        plan = generation.get("compiled_script_plan")
        if isinstance(plan, dict):
            hints = plan.get("template_hints")
            if isinstance(hints, dict):
                schema = hints.get("extraction_schema")
                if isinstance(schema, dict):
                    return schema
        hints = generation.get("template_hints")
        if isinstance(hints, dict):
            schema = hints.get("extraction_schema")
            if isinstance(schema, dict):
                return schema
    if isinstance(generated_spec_payload, dict):
        spec = generated_spec_payload.get("generated_spec")
        if isinstance(spec, dict):
            extraction_spec = spec.get("extraction_spec")
            if isinstance(extraction_spec, dict):
                # ``extraction_spec`` carries the same fields/key_fields contract.
                return extraction_spec
    return None


def _generated_spec_repair_summary(generated_spec_payload: dict | None) -> dict[str, object] | None:
    if not isinstance(generated_spec_payload, dict):
        return None
    attempts = generated_spec_payload.get("repair_attempts")
    if not isinstance(attempts, list) or not attempts:
        return None
    status_counts: dict[str, int] = {}
    for attempt in attempts:
        if not isinstance(attempt, dict):
            continue
        status = str(attempt.get("status") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
    repair_attempts_used = generated_spec_payload.get("repair_attempts_used")
    return {
        "profile": "guardrails-instructor-inspired-generated-spec-repair-summary-v1",
        "source": "generated_spec_validation",
        "repair_attempt_count": len(attempts),
        "repair_attempts_used": repair_attempts_used if isinstance(repair_attempts_used, int) else len(attempts),
        "status_counts": dict(sorted(status_counts.items())),
        "limitations": [
            "compact_summary_only",
            "not_raw_validation_errors",
            "not_raw_repair_instructions",
            "not_raw_prompt_or_completion",
        ],
    }


def _evaluation_repair_summary_for_attempts(attempts: list[dict[str, object]]) -> dict[str, object] | None:
    if not attempts:
        return None
    acceptance_status_counts: dict[str, int] = {}
    for attempt in attempts:
        if not isinstance(attempt, dict):
            continue
        acceptance = attempt.get("acceptance")
        status = acceptance.get("status") if isinstance(acceptance, dict) else None
        status_text = str(status or "unknown")
        acceptance_status_counts[status_text] = acceptance_status_counts.get(status_text, 0) + 1
    return {
        "profile": "guardrails-instructor-inspired-evaluation-repair-summary-v1",
        "source": "evaluation_feedback",
        "repair_attempt_count": len(attempts),
        "repair_cycle_count": len(attempts),
        "acceptance_status_counts": dict(sorted(acceptance_status_counts.items())),
        "limitations": [
            "compact_summary_only",
            "not_raw_evaluation_feedback",
            "not_raw_urls",
            "not_raw_field_values",
            "not_raw_prompt_or_completion",
        ],
    }


def _browser_escalation_summary(recommendation: dict[str, object] | None) -> dict[str, object] | None:
    if not isinstance(recommendation, dict):
        return None
    reasons = recommendation.get("reasons")
    reason_list = [str(reason) for reason in reasons] if isinstance(reasons, list) else []
    return {
        "profile": "stagehand-browser-use-inspired-browser-escalation-summary-v1",
        "source": "generated_workflow.browser_escalation_recommendation",
        "current_runtime_mode": recommendation.get("current_runtime_mode"),
        "recommended_runtime_mode": recommendation.get("recommended_runtime_mode"),
        "trigger": recommendation.get("trigger"),
        "reason_count": len(reason_list),
        "reasons": reason_list,
        "limitations": [
            "compact_summary_only",
            "advisory_only",
            "not_automatic_trial_rerun",
            "not_runtime_browser_capability_grant",
            "not_raw_validation_store",
        ],
    }


def _browser_escalation_recommendation(
    *,
    evaluation: object,
    runtime_capability_evidence: dict[str, object],
) -> dict[str, object] | None:
    """Return a Stagehand/browser-use-style escalation hint when the AI's
    requests-only script captured a page but failed to extract the declared
    schema fields. This produces actionable evidence for reviewers ("the next
    iteration of this script should likely be in ``selective_render`` mode"),
    without changing the current trial execution path.
    """

    if not isinstance(evaluation, dict):
        return None
    acceptance = evaluation.get("acceptance")
    if not isinstance(acceptance, dict):
        return None
    if acceptance.get("status") != "needs_review":
        return None
    if acceptance.get("reason") != "schema_validation_failures":
        return None
    if not isinstance(runtime_capability_evidence, dict):
        return None
    runtime_mode = str(runtime_capability_evidence.get("runtime_capability_decision", {}).get("runtime_mode", ""))
    if runtime_mode != RuntimeMode.REQUESTS_ONLY.value:
        return None
    requested = list(runtime_capability_evidence.get("runtime_capabilities") or [])
    if not requested:
        return None
    decision = decide_browser_escalation(
        runtime_mode=RuntimeMode.REQUESTS_ONLY,
        requested_capabilities=requested,
        signals={"rendered_content_required": True},
    )
    if decision.decision != "escalate":
        return None
    return {
        "profile": "stagehand-browser-use-inspired-browser-escalation-recommendation-v1",
        "source": "generated_workflow.browser_escalation_recommendation",
        "current_runtime_mode": decision.runtime_mode,
        "recommended_runtime_mode": decision.recommended_mode,
        "trigger": acceptance.get("reason"),
        "reasons": list(decision.reasons),
        "limitations": [
            "advisory_only",
            "not_automatic_trial_rerun",
            "not_runtime_browser_capability_grant",
        ],
    }


def build_evaluation_repair_feedback(evaluation: object) -> dict[str, object] | None:
    """Convert an evaluation payload into a structured feedback dict suitable
    for passing back to ``generate_spec`` as one ``previous_evaluation_failures``
    entry. Returns ``None`` when the evaluation does not carry repairable
    schema-validation, benchmark quality, runtime, or selector-drift failures
    (so callers don't fabricate empty feedback).

    The returned dict is intentionally compact: counts, failed field/metric
    names, aggregated mean fill rate, selector relocation counts, and a short
    human-readable summary. It never includes raw selectors, raw DOM, raw URLs,
    raw field values, expected/actual benchmark values, or full validation
    reports, so it is safe to feed back into an LLM input payload at
    10^11-capture scale.
    """

    if not isinstance(evaluation, dict):
        return None
    trial_results = evaluation.get("trial_results")
    if not isinstance(trial_results, list) or not trial_results:
        return None
    trial_count = len(trial_results)
    schema_failed_trial_count = 0
    benchmark_failed_trial_count = 0
    benchmark_schema_failed_trial_count = 0
    benchmark_confidence_failure_count = 0
    benchmark_provenance_failure_count = 0
    benchmark_example_failed_trial_count = 0
    selector_drift_failed_trial_count = 0
    runtime_failed_trial_count = 0
    failed_field_counts: dict[str, int] = {}
    failed_quality_metric_counts: dict[str, int] = {}
    failed_benchmark_schema_field_counts: dict[str, int] = {}
    example_repair_directive_candidates: list[dict[str, object]] = []
    selector_drift_repair_candidates: list[dict[str, object]] = []
    runtime_failure_counts: dict[str, int] = {}
    sum_average_fill_rate = 0.0
    sampled_average_fill_rate_count = 0
    for trial_result in trial_results:
        if not isinstance(trial_result, dict):
            continue
        if trial_result.get("success") is False:
            runtime_failed_trial_count += 1
            error_kind_text = _runtime_failure_error_kind(trial_result.get("error_kind"))
            runtime_failure_counts[error_kind_text] = runtime_failure_counts.get(error_kind_text, 0) + 1
        report = trial_result.get("script_validation_report")
        if isinstance(report, dict):
            try:
                sum_average_fill_rate += float(report.get("average_fill_rate") or 0.0)
                sampled_average_fill_rate_count += 1
            except (TypeError, ValueError):
                pass
            failed_fields = trial_result.get("failed_schema_fields")
            if isinstance(failed_fields, list) and failed_fields:
                schema_failed_trial_count += 1
                for name in failed_fields:
                    if isinstance(name, str):
                        failed_field_counts[name] = failed_field_counts.get(name, 0) + 1

        selector_drift_items = _selector_drift_repair_evidence_items(trial_result)
        if selector_drift_items:
            selector_drift_failed_trial_count += 1
            selector_drift_repair_candidates.extend(selector_drift_items)

        expectation = trial_result.get("benchmark_expectation")
        if not isinstance(expectation, dict):
            continue
        failed_quality_metric_in_trial = False
        quality_expectations = expectation.get("quality_expectations")
        if isinstance(quality_expectations, list):
            for item in quality_expectations:
                if not isinstance(item, dict) or item.get("passed") is not False:
                    continue
                metric = item.get("metric")
                if isinstance(metric, str) and metric:
                    failed_quality_metric_counts[metric] = failed_quality_metric_counts.get(metric, 0) + 1
                    failed_quality_metric_in_trial = True
        if failed_quality_metric_in_trial:
            benchmark_failed_trial_count += 1

        failed_benchmark_schema_field_in_trial = False
        schema_field_expectations = expectation.get("schema_field_expectations")
        if isinstance(schema_field_expectations, list):
            for item in schema_field_expectations:
                if not isinstance(item, dict):
                    continue
                if item.get("confidence_passed") is False:
                    benchmark_confidence_failure_count += 1
                if item.get("provenance_passed") is False:
                    benchmark_provenance_failure_count += 1
                if item.get("passed") is not False:
                    continue
                field = item.get("field")
                if isinstance(field, str) and field:
                    failed_benchmark_schema_field_counts[field] = (
                        failed_benchmark_schema_field_counts.get(field, 0) + 1
                    )
                    failed_benchmark_schema_field_in_trial = True
        if failed_benchmark_schema_field_in_trial:
            benchmark_schema_failed_trial_count += 1
        if expectation.get("passed") is False:
            example_expectations = expectation.get("example_expectations")
            if isinstance(example_expectations, dict):
                benchmark_example_failed_trial_count += 1
                example_repair_directive_candidates.append(example_expectations)
    if (
        not failed_field_counts
        and not failed_quality_metric_counts
        and not failed_benchmark_schema_field_counts
        and not runtime_failure_counts
        and not example_repair_directive_candidates
        and not selector_drift_repair_candidates
    ):
        return None
    acceptance = evaluation.get("acceptance")
    failed_fields_sorted = sorted(
        failed_field_counts.items(), key=lambda item: (-item[1], item[0])
    )
    failed_quality_metrics_sorted = sorted(
        failed_quality_metric_counts.items(), key=lambda item: (-item[1], item[0])
    )
    failed_benchmark_schema_fields_sorted = sorted(
        failed_benchmark_schema_field_counts.items(), key=lambda item: (-item[1], item[0])
    )
    runtime_failures_sorted = sorted(runtime_failure_counts.items(), key=lambda item: (-item[1], item[0]))
    example_repair_directives = _example_repair_directives(example_repair_directive_candidates)
    selector_drift_repair_directives = _selector_drift_repair_directives(selector_drift_repair_candidates)
    mean_average_fill_rate = (
        round(sum_average_fill_rate / sampled_average_fill_rate_count, 3)
        if sampled_average_fill_rate_count
        else None
    )
    return {
        "profile": "guardrails-instructor-inspired-generated-evaluation-repair-feedback-v1",
        "source": "generated_workflow.build_evaluation_repair_feedback",
        "trial_count": trial_count,
        "schema_failed_trial_count": schema_failed_trial_count,
        "benchmark_failed_trial_count": benchmark_failed_trial_count,
        "benchmark_schema_failed_trial_count": benchmark_schema_failed_trial_count,
        "benchmark_confidence_failure_count": benchmark_confidence_failure_count,
        "benchmark_provenance_failure_count": benchmark_provenance_failure_count,
        "benchmark_example_failed_trial_count": benchmark_example_failed_trial_count,
        "selector_drift_failed_trial_count": selector_drift_failed_trial_count,
        "runtime_failed_trial_count": runtime_failed_trial_count,
        "runtime_failure_profiles": _runtime_failure_profiles(runtime_failures_sorted),
        "failed_schema_fields": [name for name, _ in failed_fields_sorted],
        "failed_schema_field_counts": dict(failed_fields_sorted),
        "failed_benchmark_schema_fields": [name for name, _ in failed_benchmark_schema_fields_sorted],
        "failed_benchmark_schema_field_counts": dict(failed_benchmark_schema_fields_sorted),
        "benchmark_schema_repair_hints": _benchmark_schema_repair_hints(failed_benchmark_schema_fields_sorted),
        "failed_quality_metrics": [name for name, _ in failed_quality_metrics_sorted],
        "failed_quality_metric_counts": dict(failed_quality_metrics_sorted),
        "quality_repair_hints": _quality_repair_hints(failed_quality_metrics_sorted),
        "save_policy_repair_directives": _save_policy_repair_directives(failed_quality_metrics_sorted),
        "example_repair_directives": example_repair_directives,
        "selector_drift_repair_directives": selector_drift_repair_directives,
        "mean_average_fill_rate": mean_average_fill_rate,
        "acceptance_status": _compact_acceptance_value(
            acceptance.get("status") if isinstance(acceptance, dict) else None,
            fallback=None,
        ),
        "acceptance_reason": _compact_acceptance_value(
            acceptance.get("reason") if isinstance(acceptance, dict) else None,
            fallback=_compact_acceptance_value(
                acceptance.get("status") if isinstance(acceptance, dict) else None,
                fallback="needs_review",
            ),
        ),
        "summary": _evaluation_repair_summary(
            failed_fields_sorted,
            schema_failed_trial_count,
            trial_count,
            failed_quality_metrics_sorted=failed_quality_metrics_sorted,
            benchmark_failed_trial_count=benchmark_failed_trial_count,
            failed_benchmark_schema_fields_sorted=failed_benchmark_schema_fields_sorted,
            benchmark_schema_failed_trial_count=benchmark_schema_failed_trial_count,
            runtime_failures_sorted=runtime_failures_sorted,
            runtime_failed_trial_count=runtime_failed_trial_count,
            example_repair_directives=example_repair_directives,
            benchmark_example_failed_trial_count=benchmark_example_failed_trial_count,
            selector_drift_repair_directives=selector_drift_repair_directives,
            selector_drift_failed_trial_count=selector_drift_failed_trial_count,
        ),
        "limitations": [
            "compact_feedback_only",
            "not_raw_benchmark_expected_actual_values",
            "not_raw_example_values",
            "not_raw_field_values",
            "not_raw_urls",
            "not_raw_error_text",
            "raw_selectors_not_returned",
            "raw_dom_not_returned",
        ],
    }


def _evaluation_repair_summary(
    failed_fields_sorted: list[tuple[str, int]],
    schema_failed_trial_count: int,
    trial_count: int,
    *,
    failed_quality_metrics_sorted: list[tuple[str, int]] | None = None,
    benchmark_failed_trial_count: int = 0,
    failed_benchmark_schema_fields_sorted: list[tuple[str, int]] | None = None,
    benchmark_schema_failed_trial_count: int = 0,
    runtime_failures_sorted: list[tuple[str, int]] | None = None,
    runtime_failed_trial_count: int = 0,
    example_repair_directives: dict[str, object] | None = None,
    benchmark_example_failed_trial_count: int = 0,
    selector_drift_repair_directives: dict[str, object] | None = None,
    selector_drift_failed_trial_count: int = 0,
) -> str:
    parts: list[str] = []
    if failed_fields_sorted:
        field_phrases = [f"{name} ({count}/{trial_count} trials)" for name, count in failed_fields_sorted[:5]]
        parts.append(
            f"{schema_failed_trial_count} of {trial_count} trials failed schema validation; "
            f"missing fields: " + ", ".join(field_phrases)
        )
    if failed_quality_metrics_sorted:
        metric_phrases = [
            f"{name} ({count}/{trial_count} trials)" for name, count in failed_quality_metrics_sorted[:5]
        ]
        parts.append(
            f"{benchmark_failed_trial_count} of {trial_count} trials failed benchmark quality gates; "
            f"failed metrics: " + ", ".join(metric_phrases)
        )
    if failed_benchmark_schema_fields_sorted:
        field_phrases = [
            f"{name} ({count}/{trial_count} trials)" for name, count in failed_benchmark_schema_fields_sorted[:5]
        ]
        parts.append(
            f"{benchmark_schema_failed_trial_count} of {trial_count} trials failed benchmark schema field gates; "
            f"failed fields: " + ", ".join(field_phrases)
        )
    if runtime_failures_sorted:
        runtime_phrases = [
            f"{name} ({count}/{trial_count} trials)" for name, count in runtime_failures_sorted[:5]
        ]
        parts.append(
            f"{runtime_failed_trial_count} of {trial_count} trials failed during runtime; "
            f"error kinds: " + ", ".join(runtime_phrases)
        )
    if example_repair_directives is not None:
        fields = example_repair_directives.get("fields")
        field_text = ", ".join(str(field) for field in fields[:5]) if isinstance(fields, list) else ""
        parts.append(
            f"{benchmark_example_failed_trial_count} of {trial_count} failed benchmark trials include "
            f"wanted/negative example fingerprints"
            + (f" for fields: {field_text}" if field_text else "")
        )
    if selector_drift_repair_directives is not None:
        fields = selector_drift_repair_directives.get("fields")
        field_text = ", ".join(str(field) for field in fields[:5]) if isinstance(fields, list) else ""
        parts.append(
            f"{selector_drift_failed_trial_count} of {trial_count} trials reported selector drift repair evidence"
            + (f" for fields: {field_text}" if field_text else "")
        )
    return "; ".join(parts)


def _runtime_failure_profiles(runtime_failures_sorted: list[tuple[str, int]]) -> list[dict[str, object]]:
    return [
        {
            "error_kind": error_kind,
            "failure_count": count,
            "instruction": _runtime_failure_instruction(error_kind),
        }
        for error_kind, count in runtime_failures_sorted
    ]


def _runtime_failure_error_kind(value: object) -> str:
    if not isinstance(value, str):
        return "trial_failed"
    text = value.strip()
    if not text:
        return "trial_failed"
    if len(text) > 80 or any(marker in text.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        return "runtime_error"
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return "runtime_error"
    return text


def _compact_acceptance_value(value: object, *, fallback: str | None) -> str | None:
    if not isinstance(value, str):
        return fallback
    text = value.strip()
    if not text:
        return fallback
    if len(text) > 80 or any(marker in text.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        return fallback
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return fallback
    return text


def _runtime_failure_instruction(error_kind: str) -> str:
    if error_kind in {"TimeoutError", "timeout", "Timeout"}:
        return "Stabilize navigation, request timeouts, retries, or browser waits before extraction."
    return "Repair generated script runtime execution before refining extraction fields."


def _benchmark_schema_repair_hints(
    failed_benchmark_schema_fields_sorted: list[tuple[str, int]]
) -> list[dict[str, object]]:
    return [
        {
            "field": field,
            "failure_count": count,
            "target": f"result.fields.{field}",
            "instruction": "Populate the benchmark-required field and align confidence/provenance evidence before saving.",
        }
        for field, count in failed_benchmark_schema_fields_sorted
    ]


def _quality_repair_hints(failed_quality_metrics_sorted: list[tuple[str, int]]) -> list[dict[str, object]]:
    hints: list[dict[str, object]] = []
    for metric, count in failed_quality_metrics_sorted:
        hint = _quality_repair_hint_for_metric(metric)
        if hint is None:
            continue
        hints.append(
            {
                "metric": metric,
                "failure_count": count,
                "target": hint["target"],
                "instruction": hint["instruction"],
            }
        )
    return hints


def _save_policy_repair_directives(
    failed_quality_metrics_sorted: list[tuple[str, int]]
) -> dict[str, object] | None:
    failed_metrics = [metric for metric, _count in failed_quality_metrics_sorted]
    content_quality_metrics = {
        "require_probably_readable",
        "min_readability_score",
        "max_template_noise_ratio",
        "expected_useful_text_digest",
    }
    if not any(metric in content_quality_metrics for metric in failed_metrics):
        return None
    useful_information = [
        "reader-like main content",
        "structured records declared by the extraction schema",
    ]
    if "expected_useful_text_digest" in failed_metrics:
        useful_information.append("benchmark-matching useful text")
    return {
        "profile": "crawl4ai-readability-inspired-generated-save-policy-repair-v1",
        "source": "benchmark_quality_failures",
        "failed_metrics": failed_metrics,
        "save_policy_updates": {
            "useful_information": useful_information,
            "template_noise": [
                "navigation",
                "sidebar",
                "footer",
                "related links",
                "comments",
                "advertising",
                "repeated site chrome",
            ],
        },
        "selector_strategy": {
            "prefer": ["article", "main", "[role=main]", "content-specific containers"],
            "avoid": ["nav", "header", "footer", "aside", "comment", "related", "sponsored"],
        },
        "browser_escalation_signals": {"rendered_content_required": True},
        "limitations": [
            "directive_only",
            "not_automatic_runtime_change",
            "not_raw_benchmark_values",
            "not_raw_urls",
        ],
    }


def _example_repair_directives(candidates: list[dict[str, object]]) -> dict[str, object] | None:
    if not candidates:
        return None
    wanted_profiles = _bounded_example_profiles(candidates, "wanted_example_profiles")
    negative_profiles = _bounded_example_profiles(candidates, "negative_example_profiles")
    field_profiles = _bounded_example_profiles(candidates, "field_example_profiles")
    fields = sorted(
        {
            str(field)
            for candidate in candidates
            if isinstance(candidate.get("fields"), list)
            for field in candidate["fields"]
            if isinstance(field, str) and field
        }
        | {
            str(profile["field"])
            for profile in [*wanted_profiles, *negative_profiles, *field_profiles]
            if isinstance(profile.get("field"), str) and profile.get("field")
        }
    )
    return {
        "profile": "autoscraper-inspired-generated-example-repair-v1",
        "source": "benchmark_example_expectations",
        "wanted_example_count": sum(_safe_int(candidate.get("wanted_example_count")) for candidate in candidates),
        "negative_example_count": sum(_safe_int(candidate.get("negative_example_count")) for candidate in candidates),
        "field_example_count": sum(_safe_int(candidate.get("field_example_count")) for candidate in candidates),
        "field_count": len(fields),
        "fields": fields,
        "wanted_example_profiles": wanted_profiles,
        "negative_example_profiles": negative_profiles,
        "field_example_profiles": field_profiles,
        "instruction": (
            "Use benchmark wanted/negative example fingerprints to refine selector artifacts and save policy "
            "for these fields without copying template text."
        ),
        "limitations": [
            "compact_example_fingerprints_only",
            "not_raw_example_values",
            "not_raw_urls",
            "not_selector_model",
        ],
    }


def _selector_drift_repair_evidence_items(trial_result: dict[str, object]) -> list[dict[str, object]]:
    evidences = trial_result.get("selector_relocation_evidence")
    if not isinstance(evidences, list):
        result_payload = trial_result.get("result")
        result_dict = result_payload if isinstance(result_payload, dict) else {}
        evidences = result_dict.get("selector_relocation_evidence")
    if not isinstance(evidences, list):
        return []

    items: list[dict[str, object]] = []
    for evidence in evidences:
        if not isinstance(evidence, dict):
            continue
        decision = _selector_drift_decision(evidence.get("decision"))
        if decision not in {"needs_review", "rejected"}:
            continue
        field = _selector_drift_field_name(evidence.get("field"))
        if field is None:
            continue
        item: dict[str, object] = {
            "field": field,
            "decision": decision,
            "candidate_count": _safe_int(evidence.get("candidate_count")),
        }
        similarity = _selector_drift_similarity(evidence.get("best_similarity"))
        if similarity is not None:
            item["best_similarity"] = similarity
        items.append(item)
    return items


def _selector_drift_repair_directives(candidates: list[dict[str, object]]) -> dict[str, object] | None:
    if not candidates:
        return None

    fields: set[str] = set()
    decision_counts: dict[str, int] = {}
    similarity_buckets = {
        "high_gte_0_85": 0,
        "medium_gte_0_50": 0,
        "low_lt_0_50": 0,
        "missing": 0,
    }
    field_counts: dict[str, int] = {}
    candidate_count_total = 0
    for candidate in candidates:
        field = candidate.get("field")
        if isinstance(field, str) and field:
            fields.add(field)
            field_counts[field] = field_counts.get(field, 0) + 1
        decision = candidate.get("decision")
        if isinstance(decision, str) and decision:
            decision_counts[decision] = decision_counts.get(decision, 0) + 1
        candidate_count_total += _safe_int(candidate.get("candidate_count"))
        similarity = _selector_drift_similarity(candidate.get("best_similarity"))
        if similarity is None:
            similarity_buckets["missing"] += 1
        elif similarity >= 0.85:
            similarity_buckets["high_gte_0_85"] += 1
        elif similarity >= 0.50:
            similarity_buckets["medium_gte_0_50"] += 1
        else:
            similarity_buckets["low_lt_0_50"] += 1

    return {
        "profile": "scrapling-robula-inspired-generated-selector-drift-repair-v1",
        "source": "selector_relocation_evidence",
        "relocation_evidence_count": len(candidates),
        "field_count": len(fields),
        "fields": sorted(fields),
        "candidate_count_total": candidate_count_total,
        "decision_counts": dict(sorted(decision_counts.items())),
        "similarity_buckets": similarity_buckets,
        "field_profiles": [
            {"field": field, "relocation_evidence_count": field_counts[field]}
            for field in sorted(field_counts)
        ],
        "instruction": (
            "Repair Generated Spec selector artifacts for fields with needs_review or rejected relocation "
            "evidence before changing unrelated extraction logic."
        ),
        "limitations": [
            "compact_selector_drift_only",
            "not_selector_relocation_runtime",
            "not_auto_selector_promotion",
            "raw_selectors_not_returned",
            "raw_dom_not_returned",
            "raw_urls_not_returned",
            "raw_field_values_not_returned",
        ],
    }


def _selector_drift_decision(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().lower()
    return text if text in {"accepted", "needs_review", "rejected"} else None


def _selector_drift_field_name(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if len(text) > 80 or any(marker in text.lower() for marker in ("://", "\n", "\r", "\t")):
        return None
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return None
    return text


def _selector_drift_similarity(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _bounded_example_profiles(candidates: list[dict[str, object]], key: str, *, limit: int = 10) -> list[dict[str, object]]:
    profiles: list[dict[str, object]] = []
    seen: set[tuple[str, str, str]] = set()
    for candidate in candidates:
        raw_profiles = candidate.get(key)
        if not isinstance(raw_profiles, list):
            continue
        for raw_profile in raw_profiles:
            if not isinstance(raw_profile, dict):
                continue
            field = str(raw_profile.get("field") or "").strip()
            digest_prefix = str(raw_profile.get("digest_prefix") or "").strip()
            source = str(raw_profile.get("source") or key).strip()
            if not field or not digest_prefix:
                continue
            identity = (field, digest_prefix, source)
            if identity in seen:
                continue
            seen.add(identity)
            profiles.append({"field": field, "digest_prefix": digest_prefix, "source": source})
            if len(profiles) >= limit:
                return profiles
    return profiles


def _safe_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    return 0


def _quality_repair_hint_for_metric(metric: str) -> dict[str, str] | None:
    hints = {
        "min_non_empty_structured_fields": {
            "target": "result.fields",
            "instruction": "Populate more declared structured fields from page content before saving the record.",
        },
        "min_saved_record_count": {
            "target": "saved_records",
            "instruction": "Save more extracted business records when the page contains repeated useful items.",
        },
        "require_probably_readable": {
            "target": "readable_text_extraction.readability_signal.is_probably_readable",
            "instruction": (
                "Change selectors or save policy to capture reader-like main content instead of "
                "navigation or template text."
            ),
        },
        "min_readability_score": {
            "target": "readable_text_extraction.readability_signal.score",
            "instruction": (
                "Capture main content text and reduce boilerplate so readability_signal.score "
                "meets the expected minimum."
            ),
        },
        "max_template_noise_ratio": {
            "target": "readable_text_extraction.readability_signal.template_noise_ratio",
            "instruction": "Filter navigation, sidebar, footer, and repeated template text before saving readable content.",
        },
        "expected_useful_text_digest": {
            "target": "readable_text_extraction.readability_signal.useful_text_signature.digest",
            "instruction": (
                "Adjust selectors or save policy so the normalized useful text matches the expected "
                "benchmark digest instead of template or unrelated content."
            ),
        },
        "min_browser_trace_steps": {
            "target": "browser_action_trace.steps",
            "instruction": "Preserve enough browser action trace steps to prove required page interactions ran.",
        },
    }
    return hints.get(metric)
