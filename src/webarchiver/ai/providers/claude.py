from __future__ import annotations

import json
import os
import re
from typing import Any, Callable

from pydantic import ValidationError

from webarchiver.ai.codex_config import CodexAIConfig, resolve_codex_ai_config
from webarchiver.ai.generated_spec import GeneratedSpecV1, compile_generated_spec_to_script_plan
from webarchiver.ai.prompts import (
    GENERATED_SPEC_PROMPT,
    PAGE_SUMMARY_PROMPT,
    PromptVersion,
    SCRIPT_GENERATION_PROMPT,
    SITE_PROFILE_PROMPT,
)
from webarchiver.extract.schemas import ExtractionSchema
from webarchiver.generated_policy import build_generated_capability_policy


class LLMProviderError(RuntimeError):
    pass


class LLMProviderOutputError(LLMProviderError):
    pass


PROFILE_REQUIRED_FIELDS = (
    "suggested_script_name",
    "page_types",
    "url_patterns",
    "list_detail_relationships",
    "risk_flags",
    "confidence",
)

GENERATION_REQUIRED_FIELDS = (
    "script_name",
    "transport",
    "script_tables",
    "render_label",
    "template_hints",
    "validation_notes",
    "requested_capabilities",
)

PAGE_SUMMARY_REQUIRED_FIELDS = (
    "summary",
    "content_type",
    "language",
    "topics",
    "risk_flags",
    "confidence",
)


class ClaudeProvider:
    def __init__(
        self,
        *,
        config_resolver: Callable[[], CodexAIConfig] = resolve_codex_ai_config,
        client_factory: Callable[[CodexAIConfig], Any] | None = None,
        generate_script_file_fn: Callable[..., str] | None = None,
    ) -> None:
        self._config_resolver = config_resolver
        self._client_factory = client_factory or _default_client_factory
        self._generate_script_file = generate_script_file_fn or _default_generate_script_file

    def profile(self, *, samples: list[dict]) -> dict:
        config = self._config_resolver()
        client = self._client_factory(config)
        payload = self._call_json_response(
            client,
            config=config,
            prompt=SITE_PROFILE_PROMPT,
            input_payload={
                "samples": samples,
                "target_site_types": ["forum", "blog", "personal_site"],
            },
        )
        _require_fields(payload, PROFILE_REQUIRED_FIELDS)
        _validate_profile_payload(payload)
        return {
            "provider": "claude",
            "stage": "profile",
            "model": config.model,
            "status": "analyzed",
            "samples": len(samples),
            **payload,
            "lineage": config.public_lineage(),
            "prompt": SITE_PROFILE_PROMPT.metadata(),
        }

    def generate(self, *, profile: dict, samples: list[dict]) -> dict:
        config = self._config_resolver()
        client = self._client_factory(config)
        plan = self._call_json_response(
            client,
            config=config,
            prompt=SCRIPT_GENERATION_PROMPT,
            input_payload={"profile": profile, "samples": samples},
        )
        _require_fields(plan, GENERATION_REQUIRED_FIELDS)
        _validate_generation_plan(plan)
        template_hints = dict(plan.get("template_hints") or {})
        template_hints["render_label"] = str(plan["render_label"])
        if isinstance(plan.get("extraction_schema"), dict):
            template_hints["extraction_schema"] = plan["extraction_schema"]
        capability_policy = plan["capability_policy"]
        template_hints["capability_policy"] = capability_policy
        script_path = self._generate_script_file(
            name=str(plan["script_name"]),
            module_capture_transport=str(plan["transport"]),
            script_tables=[str(item) for item in plan["script_tables"]],
            extra_logic=template_hints,
        )
        return {
            "provider": "claude",
            "stage": "generate",
            "model": config.model,
            "profile": profile,
            "analysis": profile,
            "generation_plan": plan,
            "script_name": str(plan["script_name"]),
            "script_path": script_path,
            "capability_policy": capability_policy,
            "status": "generated",
            "lineage": config.public_lineage(),
            "prompt": SCRIPT_GENERATION_PROMPT.metadata(),
        }

    def generate_spec(self, *, profile: dict, samples: list[dict]) -> dict:
        config = self._config_resolver()
        client = self._client_factory(config)
        payload = self._call_json_response(
            client,
            config=config,
            prompt=GENERATED_SPEC_PROMPT,
            input_payload={"profile": profile, "samples": samples},
        )
        try:
            spec = GeneratedSpecV1.model_validate(payload)
        except ValidationError as exc:
            raise LLMProviderOutputError(f"generated_spec is invalid: {exc.errors()[0]['msg']}") from exc
        compiled_plan = compile_generated_spec_to_script_plan(spec)
        return {
            "provider": "claude",
            "stage": "generate_spec",
            "model": config.model,
            "status": "generated_spec",
            "profile": profile,
            "generated_spec": spec.model_dump(mode="json", exclude_none=True),
            "review_summary": spec.review_summary(),
            "comparable_spec": spec.comparable_dict(),
            "compiled_script_plan": compiled_plan,
            "lineage": config.public_lineage(),
            "prompt": GENERATED_SPEC_PROMPT.metadata(),
        }

    def evaluate(self, *, archive_service, db, script_id: int, trial_urls: list[str] | None) -> dict:
        trial_results: list[dict[str, object]] = []
        successes = 0
        failures = 0
        for url in trial_urls or []:
            try:
                result = archive_service.capture_url_with_script(db, url=url, script_id=script_id, use_worker=True)
            except Exception as exc:
                failures += 1
                trial_results.append(
                    {
                        "url": url,
                        "success": False,
                        "error_kind": type(exc).__name__,
                        "error": str(exc),
                    }
                )
                continue

            success = _trial_result_succeeded(result)
            successes += 1 if success else 0
            failures += 0 if success else 1
            trial_results.append({"url": url, "success": success, "result": result})

        acceptance = _acceptance_status(total=len(trial_results), successes=successes, failures=failures)
        return {
            "provider": "claude",
            "stage": "evaluate",
            "trial_count": len(trial_results),
            "successful_trials": successes,
            "failed_trials": failures,
            "trial_results": trial_results,
            "acceptance": acceptance,
        }

    def summarize_page(self, snapshot: dict) -> dict:
        config = self._config_resolver()
        client = self._client_factory(config)
        summary = self._call_json_response(
            client,
            config=config,
            prompt=PAGE_SUMMARY_PROMPT,
            input_payload={"snapshot": snapshot},
        )
        _require_fields(summary, PAGE_SUMMARY_REQUIRED_FIELDS)
        _validate_page_summary(summary)
        return {
            **summary,
            "provider": "claude",
            "stage": "summarize_page",
            "model": config.model,
            "status": "summarized",
            "lineage": config.public_lineage(),
            "prompt": PAGE_SUMMARY_PROMPT.metadata(),
        }

    def _call_json_response(
        self,
        client: Any,
        *,
        config: CodexAIConfig,
        prompt: PromptVersion,
        input_payload: dict[str, object],
    ) -> dict:
        try:
            response = client.responses.create(
                model=config.model,
                instructions=prompt.instructions,
                input=json.dumps(input_payload, ensure_ascii=False),
                text={
                    "format": {
                        "type": "json_schema",
                        "name": prompt.schema_name,
                        "schema": prompt.response_schema,
                        "strict": True,
                    }
                },
            )
        except Exception as exc:
            raise LLMProviderError(_request_failure_message(exc)) from exc
        return _parse_json_response(response)


def _default_client_factory(config: CodexAIConfig):
    from openai import OpenAI

    return OpenAI(
        api_key=config.api_key,
        base_url=config.base_url,
        timeout=_resolve_request_timeout_seconds(),
    )


def _resolve_request_timeout_seconds() -> float:
    raw_value = os.environ.get("WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS", "").strip()
    if not raw_value:
        return 20.0
    try:
        timeout = float(raw_value)
    except ValueError as exc:
        raise LLMProviderError("WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS must be a number") from exc
    if timeout <= 0:
        raise LLMProviderError("WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS must be greater than 0")
    return timeout


def _default_generate_script_file(**kwargs) -> str:
    from webarchiver.application.script_generation import generate_script_file

    return generate_script_file(**kwargs)


def _request_failure_message(exc: Exception) -> str:
    parts = [f"model request failed: {type(exc).__name__}"]
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        parts.append(f"status_code={status_code}")
    code = getattr(exc, "code", None)
    if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", code):
        parts.append(f"code={code}")
    return " ".join(parts)


def _parse_json_response(response: Any) -> dict:
    text = getattr(response, "output_text", None)
    if text is None and isinstance(response, dict):
        text = response.get("output_text")
    if not isinstance(text, str):
        raise LLMProviderOutputError("model response did not include output_text")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMProviderOutputError("model response must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise LLMProviderOutputError("model response JSON must be an object")
    return payload


def _require_fields(payload: dict, required_fields: tuple[str, ...]) -> None:
    missing = [field for field in required_fields if field not in payload]
    if missing:
        raise LLMProviderOutputError(f"model response missing required field: {missing[0]}")


def _validate_profile_payload(payload: dict) -> None:
    _require_non_empty_string(payload, "suggested_script_name")
    _require_list(payload, "page_types")
    _require_list(payload, "url_patterns")
    _require_list(payload, "list_detail_relationships")
    _require_list(payload, "risk_flags")
    _require_number(payload, "confidence")


def _validate_generation_plan(plan: dict) -> None:
    _require_non_empty_string(plan, "script_name")
    _require_non_empty_string(plan, "transport")
    _require_list(plan, "script_tables")
    _require_non_empty_string(plan, "render_label")
    if not isinstance(plan.get("template_hints"), dict):
        raise LLMProviderOutputError("template_hints must be an object")
    _require_list(plan, "validation_notes")
    _require_list(plan, "requested_capabilities")
    if "extraction_schema" in plan and plan["extraction_schema"] is not None:
        plan["extraction_schema"] = _normalize_extraction_schema(plan["extraction_schema"])
    try:
        capability_policy = build_generated_capability_policy(
            script_name=plan["script_name"],
            transport=plan["transport"],
            script_tables=plan["script_tables"],
            requested_capabilities=plan["requested_capabilities"],
            extraction_schema=plan.get("extraction_schema"),
        )
    except ValueError as exc:
        raise LLMProviderOutputError(str(exc)) from exc
    if capability_policy["status"] != "allowed":
        failures = capability_policy.get("failures")
        if isinstance(failures, list) and failures:
            raise LLMProviderOutputError(str(failures[0]))
        raise LLMProviderOutputError("generation capability policy blocked generated script")
    plan["requested_capabilities"] = capability_policy["requested_capabilities"]
    plan["capability_policy"] = capability_policy


def _normalize_extraction_schema(value: object) -> dict[str, object]:
    try:
        schema = ExtractionSchema.model_validate(value)
    except ValidationError as exc:
        raise LLMProviderOutputError(f"extraction_schema is invalid: {exc.errors()[0]['msg']}") from exc
    return schema.model_dump(mode="json")


def _validate_page_summary(summary: dict) -> None:
    _require_non_empty_string(summary, "summary")
    _require_non_empty_string(summary, "content_type")
    _require_non_empty_string(summary, "language")
    _require_list(summary, "topics")
    _require_list(summary, "risk_flags")
    _require_number(summary, "confidence")


def _require_non_empty_string(payload: dict, field: str) -> None:
    value = payload.get(field)
    if not isinstance(value, str) or not value.strip():
        raise LLMProviderOutputError(f"{field} must be a non-empty string")


def _require_list(payload: dict, field: str) -> None:
    if not isinstance(payload.get(field), list):
        raise LLMProviderOutputError(f"{field} must be a list")


def _require_number(payload: dict, field: str) -> None:
    value = payload.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LLMProviderOutputError(f"{field} must be a number")


def _trial_result_succeeded(result: object) -> bool:
    if not isinstance(result, dict):
        return False
    if result.get("capture_id") is not None:
        return True
    return result.get("status") in {"trial_captured", "captured"}


def _acceptance_status(*, total: int, successes: int, failures: int) -> dict[str, str]:
    if total == 0:
        return {"status": "not_evaluated", "reason": "no_trial_urls"}
    if successes == total:
        return {"status": "accepted", "reason": "all_trials_succeeded"}
    if successes > 0 and failures > 0:
        return {"status": "needs_review", "reason": "mixed_trial_results"}
    return {"status": "rejected", "reason": "no_successful_trials"}
