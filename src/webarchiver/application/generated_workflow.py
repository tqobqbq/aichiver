from __future__ import annotations

from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.ai.domain_analysis import analyze_domain
from webarchiver.ai.script_generator import generate_script
from webarchiver.ai.providers.claude import ClaudeProvider
from webarchiver.application.archive_service import ArchiveService
from webarchiver.application.generated_benchmarks import (
    GeneratedScriptBenchmarkDatasetService,
    score_evaluation_against_benchmark_cases,
)
from webarchiver.application.generated_runs import record_generated_script_run
from webarchiver.router_admin import get_router_map
from webarchiver.application.script_generation import register_generated_script


class GeneratedScriptWorkflow:
    def __init__(
        self,
        *,
        provider: Any | None = None,
        archive_service: ArchiveService | None = None,
        analyze_domain_fn: Callable[[Any, list[dict]], dict] = analyze_domain,
        generate_script_fn: Callable[[Any, dict, list[dict]], dict] = generate_script,
        register_generated_script_fn: Callable[[Session, str], Any] = register_generated_script,
        record_generated_run_fn: Callable[..., Any] = record_generated_script_run,
        get_router_map_fn: Callable[[], dict[str, str]] = get_router_map,
        benchmark_dataset_service: GeneratedScriptBenchmarkDatasetService | None = None,
    ) -> None:
        self.provider = provider or ClaudeProvider()
        self.archive_service = archive_service or ArchiveService()
        self._analyze_domain = analyze_domain_fn
        self._generate_script = generate_script_fn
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
    ) -> dict[str, object]:
        profile = self._analyze_domain(self.provider, samples)
        if suggested_script_name:
            profile["suggested_script_name"] = suggested_script_name
        generation = self._generate_script(self.provider, profile, samples)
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
        if isinstance(profile, dict) and isinstance(profile.get("lineage"), dict):
            lineage.update(profile["lineage"])
        if isinstance(generation, dict) and isinstance(generation.get("lineage"), dict):
            lineage.update(generation["lineage"])
        provider_name = (
            evaluation.get("provider")
            if isinstance(evaluation, dict) and evaluation.get("provider")
            else generation.get("provider")
            if isinstance(generation, dict) and generation.get("provider")
            else profile.get("provider")
            if isinstance(profile, dict) and profile.get("provider")
            else type(self.provider).__name__
        )
        registration = {
            "script_id": script.id,
            "status": script.status.value,
            "router_registered": bool(apex_domain and router_map.get(apex_domain)),
            "router_target": router_map.get(apex_domain) if apex_domain else None,
        }
        result = {
            "profile": profile,
            "generation": generation,
            "evaluation": evaluation,
            "registration": registration,
            "provider": provider_name,
            "pipeline_stage": "evaluate",
            "acceptance": acceptance,
            "lineage": lineage,
            "benchmark_dataset_id": benchmark_dataset_id,
            "script_id": script.id,
            "script_path": generation["script_path"],
            "script_name": generation["script_name"],
            "status": script.status.value,
        }
        run = self._record_generated_run(
            db,
            script_id=script.id,
            samples=samples,
            profile=profile,
            generation=generation,
            evaluation=evaluation,
            registration=registration,
            provider=provider_name,
            pipeline_stage="evaluate",
            acceptance=acceptance,
            lineage=lineage,
        )
        result["run_id"] = run.id
        return result
