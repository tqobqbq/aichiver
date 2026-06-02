from __future__ import annotations

import json
import hashlib
import logging
import os
import random
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from webarchiver.ai.codex_config import CodexAIConfig, resolve_codex_ai_config
from webarchiver.ai.generated_spec import (
    GeneratedSpecV1,
    compile_generated_spec_to_script_plan,
    generated_spec_validation_feedback,
)
from webarchiver.ai.prompts import (
    GENERATED_SPEC_PROMPT,
    PAGE_SUMMARY_PROMPT,
    PromptVersion,
    SCRIPT_GENERATION_PROMPT,
    SITE_AI_PRODUCTION_REVIEW_PROMPT,
    SITE_PROFILE_PROMPT,
)
from webarchiver.extract.runtime import ScriptValidationRuntime
from webarchiver.extract.schemas import ExtractionSchema, ScriptContract
from webarchiver.ai.generated_policy import build_generated_capability_policy


class LLMProviderError(RuntimeError):
    pass


class LLMProviderOutputError(LLMProviderError):
    def __init__(self, message: str, *, feedback: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.feedback = feedback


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

PRODUCTION_REVIEW_REQUIRED_FIELDS = (
    "decision",
    "reason",
    "note",
)


logger = logging.getLogger(__name__)

_DEFAULT_MAX_RETRIES = 3
_DEFAULT_BASE_DELAY = 1.0
_DEFAULT_MAX_DELAY = 30.0
_CIRCUIT_BREAKER_THRESHOLD = 5
_CIRCUIT_BREAKER_COOLDOWN = 60.0
_AI_CALL_METADATA_KEY = "__webarchiver_ai_call"
_AI_RESPONSE_CACHE: dict[str, tuple[float, dict[str, object]]] = {}

_PROMPT_TIMEOUT_MAP = {
    "page_summary": 20.0,
    "site_profile": 30.0,
    "script_generation": 60.0,
    "generated_spec": 60.0,
}


def _resolve_max_retries() -> int:
    raw = os.environ.get("WEBARCHIVER_AI_MAX_RETRIES", "").strip()
    if not raw:
        return _DEFAULT_MAX_RETRIES
    try:
        return max(0, int(raw))
    except ValueError:
        return _DEFAULT_MAX_RETRIES


def _is_retryable_error(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        if status_code == 429:
            return True
        if status_code >= 500:
            return True
        return False
    exc_type = type(exc).__name__.lower()
    return any(keyword in exc_type for keyword in ("timeout", "connection", "network"))


def _retry_delay(
    attempt: int,
    base_delay: float = _DEFAULT_BASE_DELAY,
    max_delay: float = _DEFAULT_MAX_DELAY,
) -> float:
    delay = min(base_delay * (2 ** attempt), max_delay)
    jitter = random.uniform(0, delay * 0.25)
    return delay + jitter


def _timeout_for_prompt(prompt: PromptVersion) -> float:
    env_override = os.environ.get("WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS", "").strip()
    if env_override:
        try:
            return float(env_override)
        except ValueError:
            pass
    return _PROMPT_TIMEOUT_MAP.get(prompt.schema_name, 30.0)


@dataclass
class _CircuitBreaker:
    threshold: int | None = None
    cooldown_seconds: float | None = None
    _consecutive_failures: int = field(default=0, init=False)
    _last_failure_at: float = field(default=0.0, init=False)
    _state: str = field(default="closed", init=False)

    def __post_init__(self) -> None:
        self.threshold = self.threshold or _resolve_circuit_breaker_failure_threshold()
        self.cooldown_seconds = self.cooldown_seconds or _resolve_circuit_breaker_cooldown_seconds()

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._state = "closed"

    def record_failure(self) -> None:
        self._consecutive_failures += 1
        self._last_failure_at = time.monotonic()
        if self._consecutive_failures >= int(self.threshold or _CIRCUIT_BREAKER_THRESHOLD):
            self._state = "open"
            logger.warning(
                "LLM circuit breaker opened after %d consecutive failures",
                self._consecutive_failures,
            )

    def allow_request(self) -> bool:
        if not _env_bool("WEBARCHIVER_AI_CIRCUIT_BREAKER_ENABLED", default=True):
            return True
        if self._state == "closed":
            return True
        if self._state == "open":
            elapsed = time.monotonic() - self._last_failure_at
            if elapsed >= float(self.cooldown_seconds or _CIRCUIT_BREAKER_COOLDOWN):
                self._state = "half_open"
                logger.info("LLM circuit breaker entering half-open state")
                return True
            return False
        return True

    @property
    def state(self) -> str:
        return self._state

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures


class CircuitBreakerOpenError(LLMProviderError):
    pass


class LLMProviderBudgetError(LLMProviderError):
    pass


class ClaudeProvider:
    def __init__(
        self,
        *,
        config_resolver: Callable[[], CodexAIConfig] = resolve_codex_ai_config,
        client_factory: Callable[[CodexAIConfig], Any] | None = None,
    ) -> None:
        self._config_resolver = config_resolver
        self._client_factory = client_factory or _default_client_factory
        self._circuit_breaker = _CircuitBreaker()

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
        ai_call = _pop_ai_call_metadata(payload)
        _require_fields(payload, PROFILE_REQUIRED_FIELDS)
        _validate_profile_payload(payload)
        return {
            "provider": "claude",
            "stage": "profile",
            "model": config.model,
            "status": "analyzed",
            "samples": len(samples),
            **payload,
            "ai_call": ai_call,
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
        ai_call = _pop_ai_call_metadata(plan)
        _require_fields(plan, GENERATION_REQUIRED_FIELDS)
        _validate_generation_plan(plan)
        template_hints = dict(plan.get("template_hints") or {})
        template_hints["render_label"] = str(plan["render_label"])
        if isinstance(plan.get("extraction_schema"), dict):
            template_hints["extraction_schema"] = plan["extraction_schema"]
        capability_policy = plan["capability_policy"]
        template_hints["capability_policy"] = capability_policy
        plan["template_hints"] = template_hints
        return {
            "provider": "claude",
            "stage": "generate",
            "model": config.model,
            "profile": profile,
            "analysis": profile,
            "generation_plan": plan,
            "script_name": str(plan["script_name"]),
            "template_hints": template_hints,
            "capability_policy": capability_policy,
            "status": "planned",
            "ai_call": ai_call,
            "lineage": config.public_lineage(),
            "prompt": SCRIPT_GENERATION_PROMPT.metadata(),
        }

    def generate_spec(
        self,
        *,
        profile: dict,
        samples: list[dict],
        max_repair_attempts: int = 0,
        previous_evaluation_failures: list[dict] | None = None,
        rewrite_context: dict | None = None,
        site_ai_context: dict[str, object] | None = None,
        tools: list[dict[str, object]] | None = None,
        tool_executor: Any | None = None,
    ) -> dict:
        """Generate a ``GeneratedSpecV1`` payload, optionally repairing failures.

        When ``max_repair_attempts > 0`` the provider re-calls the LLM after a
        validation failure, attaching the previous attempt's structured errors
        to the input payload so the model can correct its own output. The
        returned dict includes ``repair_attempts`` evidence; on terminal
        failure the raised ``LLMProviderOutputError`` carries the cumulative
        feedback for downstream review.

        When ``previous_evaluation_failures`` is provided, the entries are
        attached as ``previous_evaluation_failures`` on the LLM input payload
        so the model knows which *trial outcomes* (not just spec-validation
        errors) the prior generation failed. This lets a workflow-level retry
        cycle (or an operator re-trigger) pass schema-validation feedback
        back into the next ``generate_spec`` call.
        """

        if isinstance(max_repair_attempts, bool) or max_repair_attempts < 0:
            raise ValueError("max_repair_attempts must be >= 0")
        if previous_evaluation_failures is not None and not isinstance(previous_evaluation_failures, list):
            raise ValueError("previous_evaluation_failures must be a list of feedback dicts")
        if rewrite_context is not None and not isinstance(rewrite_context, dict):
            raise ValueError("rewrite_context must be a dict")
        if site_ai_context is not None and not isinstance(site_ai_context, dict):
            raise ValueError("site_ai_context must be a dict")
        if tools is not None and not isinstance(tools, list):
            raise ValueError("tools must be a list")
        if tools and not callable(tool_executor):
            raise ValueError("tool_executor is required when tools are provided")

        config = self._config_resolver()
        client = self._client_factory(config)
        previous_attempt_errors: list[dict[str, object]] = []
        repair_attempts: list[dict[str, object]] = []
        evaluation_failures = list(previous_evaluation_failures or [])

        for attempt_index in range(max_repair_attempts + 1):
            input_payload: dict[str, object] = {"profile": profile, "samples": samples}
            if previous_attempt_errors:
                input_payload["previous_attempt_validation_errors"] = previous_attempt_errors
            if evaluation_failures:
                input_payload["previous_evaluation_failures"] = evaluation_failures
            if rewrite_context:
                input_payload["rewrite_context"] = rewrite_context
            if site_ai_context:
                input_payload["site_ai_context"] = site_ai_context
            payload = self._call_json_response(
                client,
                config=config,
                prompt=GENERATED_SPEC_PROMPT,
                input_payload=input_payload,
                tools=tools,
                tool_executor=tool_executor,
            )
            ai_call = _pop_ai_call_metadata(payload)
            try:
                spec = GeneratedSpecV1.model_validate(payload)
            except ValidationError as exc:
                feedback = generated_spec_validation_feedback(exc)
                attempt_record = {
                    "attempt": attempt_index + 1,
                    "status": str(feedback.get("status", "invalid")),
                    "error_count": int(feedback.get("error_count", 0) or 0),
                    "errors": list(feedback.get("errors") or []),
                    "repair_instructions": list(feedback.get("repair_instructions") or []),
                }
                repair_attempts.append(attempt_record)
                if attempt_index >= max_repair_attempts:
                    final_feedback = dict(feedback)
                    if max_repair_attempts > 0:
                        final_feedback["repair_attempts"] = repair_attempts
                        final_feedback["repair_attempts_used"] = attempt_index
                    raise LLMProviderOutputError(
                        _generated_spec_validation_error_message(feedback),
                        feedback=final_feedback,
                    ) from exc
                previous_attempt_errors.append(
                    {
                        "attempt": attempt_index + 1,
                        "errors": list(feedback.get("errors") or []),
                        "repair_instructions": list(feedback.get("repair_instructions") or []),
                    }
                )
                continue

            generated_spec = spec.model_dump(mode="json", exclude_none=True)
            if spec.decision == "refuse_generation":
                result = {
                    "provider": "claude",
                    "stage": "generate_spec",
                    "model": config.model,
                    "status": "refused",
                    "profile": profile,
                    "generated_spec": generated_spec,
                    "review_summary": spec.review_summary(),
                    "comparable_spec": spec.comparable_dict(),
                    "refusal": {
                        "reason": spec.refusal_reason,
                        "recommended_action": spec.recommended_action,
                    },
                    "ai_call": ai_call,
                    "lineage": config.public_lineage(),
                    "prompt": GENERATED_SPEC_PROMPT.metadata(),
                }
                if repair_attempts:
                    result["repair_attempts"] = repair_attempts
                    result["repair_attempts_used"] = attempt_index
                return result
            compiled_plan = compile_generated_spec_to_script_plan(spec)
            result: dict[str, object] = {
                "provider": "claude",
                "stage": "generate_spec",
                "model": config.model,
                "status": "generated_spec",
                "profile": profile,
                "generated_spec": generated_spec,
                "review_summary": spec.review_summary(),
                "comparable_spec": spec.comparable_dict(),
                "compiled_script_plan": compiled_plan,
                "ai_call": ai_call,
                "lineage": config.public_lineage(),
                "prompt": GENERATED_SPEC_PROMPT.metadata(),
            }
            if repair_attempts:
                result["repair_attempts"] = repair_attempts
                result["repair_attempts_used"] = attempt_index
            return result

        # Unreachable: the loop returns on success or raises on terminal failure.
        raise LLMProviderOutputError("generate_spec exhausted repair attempts without resolution")

    def evaluate(
        self,
        *,
        archive_service,
        db,
        script_id: int,
        trial_urls: list[str] | None,
        extraction_schema: dict | None = None,
    ) -> dict:
        trial_results: list[dict[str, object]] = []
        successes = 0
        failures = 0
        schema_validation_failures = 0
        validator: ScriptValidationRuntime | None = None
        contract: ScriptContract | None = None
        if extraction_schema is not None:
            try:
                schema = ExtractionSchema.model_validate(extraction_schema)
            except ValidationError as exc:
                raise LLMProviderOutputError(
                    f"extraction_schema is invalid: {exc.errors()[0]['msg']}"
                ) from exc
            contract = ScriptContract(
                script_source="",
                extraction_schema=schema,
                key_fields=list(schema.key_fields),
            )
            validator = ScriptValidationRuntime()
        for url in trial_urls or []:
            try:
                result = archive_service.capture_url_with_script(
                    db,
                    url=url,
                    script_id=script_id,
                    use_worker=True,
                    include_readability_signal=True,
                )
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
            trial_record: dict[str, object] = {"url": url, "success": success, "result": result}
            if validator is not None and contract is not None:
                report = validator.validate_script_contract(
                    contract,
                    _records_for_validation(result),
                )
                trial_record["script_validation_report"] = report.model_dump()
                failed_fields = [
                    name for name, rate in report.field_fill_rate.items() if rate < 0.6
                ]
                trial_record["failed_schema_fields"] = failed_fields
                if failed_fields:
                    schema_validation_failures += 1
            trial_results.append(trial_record)

        acceptance = _acceptance_status(
            total=len(trial_results),
            successes=successes,
            failures=failures,
            schema_validation_failures=schema_validation_failures,
        )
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
        ai_call = _pop_ai_call_metadata(summary)
        _require_fields(summary, PAGE_SUMMARY_REQUIRED_FIELDS)
        _validate_page_summary(summary)
        return {
            **summary,
            "provider": "claude",
            "stage": "summarize_page",
            "model": config.model,
            "status": "summarized",
            "ai_call": ai_call,
            "lineage": config.public_lineage(),
            "prompt": PAGE_SUMMARY_PROMPT.metadata(),
        }

    def review_site_ai_production(self, *, summary: dict[str, object]) -> dict[str, object]:
        if not isinstance(summary, dict):
            raise ValueError("summary must be a dict")
        config = self._config_resolver()
        client = self._client_factory(config)
        payload = self._call_json_response(
            client,
            config=config,
            prompt=SITE_AI_PRODUCTION_REVIEW_PROMPT,
            input_payload={"summary": summary},
        )
        ai_call = _pop_ai_call_metadata(payload)
        _require_fields(payload, PRODUCTION_REVIEW_REQUIRED_FIELDS)
        decision = str(payload.get("decision") or "").strip()
        if decision not in {"continue", "freeze_and_rewrite", "request_human_review", "update_notes"}:
            raise LLMProviderOutputError("site AI production review returned invalid decision")
        return {
            **payload,
            "provider": "claude",
            "stage": "site_ai_production_review",
            "model": config.model,
            "status": "reviewed",
            "ai_call": ai_call,
            "lineage": config.public_lineage(),
            "prompt": SITE_AI_PRODUCTION_REVIEW_PROMPT.metadata(),
        }

    def _call_json_response(
        self,
        client: Any,
        *,
        config: CodexAIConfig,
        prompt: PromptVersion,
        input_payload: dict[str, object],
        tools: list[dict[str, object]] | None = None,
        tool_executor: Any | None = None,
    ) -> dict:
        if not self._circuit_breaker.allow_request():
            raise CircuitBreakerOpenError(
                f"LLM circuit breaker is open (state={self._circuit_breaker.state}), "
                f"failing fast to avoid overwhelming the API"
            )
        input_json = json.dumps(input_payload, ensure_ascii=False)
        budget_metadata = _enforce_ai_runtime_budget(
            config=config,
            prompt=prompt,
            input_json=input_json,
        )
        cache_policy = _ai_response_cache_policy()
        use_tools = bool(tools)
        cache_key = _ai_response_cache_key(config=config, prompt=prompt, input_json=input_json)
        if cache_policy["enabled"] and not use_tools:
            cached = _get_ai_response_cache_entry(
                cache_key,
                ttl_seconds=cache_policy["ttl_seconds"],
                cache_policy=cache_policy,
            )
            if cached is not None:
                result = _copy_json_dict(cached)
                result[_AI_CALL_METADATA_KEY] = _ai_call_metadata(
                    None,
                    config=config,
                    prompt=prompt,
                    attempt_count=0,
                    started_at=time.monotonic(),
                    runtime_budget=budget_metadata,
                    response_cache=_ai_response_cache_metadata(
                        cache_policy=cache_policy,
                        cache_key=cache_key,
                        cache_hit=True,
                        cache_write=False,
                    ),
                )
                return result
        max_retries = _resolve_max_retries()
        last_exc: Exception | None = None
        started_at = time.monotonic()
        for attempt in range(max_retries + 1):
            try:
                request_payload: dict[str, object] = {
                    "model": config.model,
                    "instructions": prompt.instructions,
                    "input": input_json,
                    "text": {
                        "format": {
                            "type": "json_schema",
                            "name": prompt.schema_name,
                            "schema": prompt.response_schema,
                            "strict": True,
                        }
                    },
                }
                max_output_tokens = budget_metadata.get("max_output_tokens")
                if isinstance(max_output_tokens, int):
                    request_payload["max_output_tokens"] = max_output_tokens
                if use_tools:
                    request_payload["tools"] = tools
                response = _call_responses_with_tools(
                    client,
                    request_payload,
                    tool_executor=tool_executor if callable(tool_executor) else None,
                    max_tool_rounds=_resolve_max_tool_rounds(),
                )
                result = _parse_json_response(response)
                cache_write = False
                if cache_policy["enabled"] and not use_tools:
                    _store_ai_response_cache_entry(
                        cache_key,
                        result,
                        max_entries=cache_policy["max_entries"],
                        cache_policy=cache_policy,
                    )
                    cache_write = True
                result[_AI_CALL_METADATA_KEY] = _ai_call_metadata(
                    response,
                    config=config,
                    prompt=prompt,
                    attempt_count=attempt + 1,
                    started_at=started_at,
                    runtime_budget=budget_metadata,
                    response_cache=_ai_response_cache_metadata(
                        cache_policy=cache_policy,
                        cache_key=cache_key,
                        cache_hit=False,
                        cache_write=cache_write,
                    ),
                )
                self._circuit_breaker.record_success()
                return result
            except LLMProviderOutputError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt < max_retries and _is_retryable_error(exc):
                    delay = _retry_delay(attempt)
                    logger.info(
                        "LLM request failed (attempt %d/%d), retrying in %.1fs: %s",
                        attempt + 1,
                        max_retries + 1,
                        delay,
                        _request_failure_message(exc),
                    )
                    time.sleep(delay)
                    continue
                self._circuit_breaker.record_failure()
                raise LLMProviderError(_request_failure_message(exc)) from exc
        self._circuit_breaker.record_failure()
        raise LLMProviderError(_request_failure_message(last_exc)) from last_exc


def _default_client_factory(config: CodexAIConfig):
    from openai import OpenAI

    return OpenAI(
        api_key=config.api_key,
        base_url=config.base_url,
        timeout=_resolve_request_timeout_seconds() or 30.0,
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


def _resolve_max_tool_rounds() -> int:
    return _env_positive_int("WEBARCHIVER_AI_MAX_TOOL_ROUNDS") or 8


def _resolve_circuit_breaker_failure_threshold() -> int:
    return _env_positive_int("WEBARCHIVER_AI_CIRCUIT_BREAKER_FAILURE_THRESHOLD") or _CIRCUIT_BREAKER_THRESHOLD


def _resolve_circuit_breaker_cooldown_seconds() -> float:
    raw_value = os.environ.get("WEBARCHIVER_AI_CIRCUIT_BREAKER_COOLDOWN_SECONDS", "").strip()
    if not raw_value:
        return _CIRCUIT_BREAKER_COOLDOWN
    try:
        cooldown = float(raw_value)
    except ValueError as exc:
        raise LLMProviderBudgetError("WEBARCHIVER_AI_CIRCUIT_BREAKER_COOLDOWN_SECONDS must be a number") from exc
    if cooldown <= 0:
        raise LLMProviderBudgetError("WEBARCHIVER_AI_CIRCUIT_BREAKER_COOLDOWN_SECONDS must be greater than 0")
    return cooldown


def _enforce_ai_runtime_budget(
    *,
    config: CodexAIConfig,
    prompt: PromptVersion,
    input_json: str,
) -> dict[str, object]:
    if not _env_bool("WEBARCHIVER_AI_CALLS_ENABLED", default=True):
        raise LLMProviderBudgetError("AI provider call blocked by runtime budget: calls_disabled")
    allowed_models = _env_csv("WEBARCHIVER_AI_ALLOWED_MODELS")
    if allowed_models and config.model not in allowed_models:
        raise LLMProviderBudgetError("AI provider call blocked by runtime budget: model_not_allowed")
    input_bytes = len(input_json.encode("utf-8"))
    max_input_bytes = _env_positive_int("WEBARCHIVER_AI_MAX_INPUT_BYTES")
    if max_input_bytes is not None and input_bytes > max_input_bytes:
        raise LLMProviderBudgetError("AI provider call blocked by runtime budget: input_too_large")
    max_output_tokens = _env_positive_int("WEBARCHIVER_AI_MAX_OUTPUT_TOKENS")
    return {
        "profile": "webarchiver-ai-provider-runtime-budget-gate-v1",
        "calls_enabled": True,
        "model_allowed": True,
        "circuit_breaker": _ai_circuit_breaker_policy_metadata(),
        "allowed_model_policy": "allowlist" if allowed_models else "unrestricted",
        "prompt_key": prompt.key,
        "prompt_schema_name": prompt.schema_name,
        "input_payload_bytes": input_bytes,
        "max_input_payload_bytes": max_input_bytes,
        "max_output_tokens": max_output_tokens,
        "output_token_limit_sent_to_provider": max_output_tokens is not None,
        "enforced_before_provider_call": True,
        "prompt_text_persisted": False,
        "completion_text_persisted": False,
        "input_payload_returned": False,
    }


def _ai_circuit_breaker_policy_metadata() -> dict[str, object]:
    return {
        "profile": "webarchiver-ai-provider-circuit-breaker-policy-v1",
        "enabled": _env_bool("WEBARCHIVER_AI_CIRCUIT_BREAKER_ENABLED", default=True),
        "scope": "single_process_provider_instance",
        "failure_threshold": _resolve_circuit_breaker_failure_threshold(),
        "cooldown_seconds": _resolve_circuit_breaker_cooldown_seconds(),
        "state_returned_on_open_error": True,
        "provider_error_text_returned": False,
        "request_input_returned": False,
    }


def _ai_response_cache_policy() -> dict[str, object]:
    enabled = _env_bool("WEBARCHIVER_AI_RESPONSE_CACHE_ENABLED", default=False)
    max_entries = _env_positive_int("WEBARCHIVER_AI_RESPONSE_CACHE_MAX_ENTRIES") or 256
    ttl_seconds = _env_positive_int("WEBARCHIVER_AI_RESPONSE_CACHE_TTL_SECONDS")
    backend = os.environ.get("WEBARCHIVER_AI_RESPONSE_CACHE_BACKEND", "memory").strip().lower() or "memory"
    if backend not in {"memory", "local_json"}:
        backend = "memory"
    cache_dir = os.environ.get("WEBARCHIVER_AI_RESPONSE_CACHE_DIR", ".artifacts/ai-response-cache").strip()
    max_entry_bytes = _env_positive_int("WEBARCHIVER_AI_RESPONSE_CACHE_MAX_ENTRY_BYTES") or 262_144
    return {
        "profile": "webarchiver-ai-provider-response-cache-policy-v1",
        "enabled": enabled,
        "scope": "local_filesystem_json" if backend == "local_json" else "single_process_memory",
        "backend": backend,
        "max_entries": max_entries,
        "ttl_seconds": ttl_seconds,
        "cache_dir": cache_dir,
        "cache_dir_configured": bool(cache_dir),
        "max_entry_bytes": max_entry_bytes,
        "stores_request_input": False,
        "stores_prompt_text": False,
        "stores_raw_completion_text": False,
        "stores_parsed_response_json": backend == "local_json",
        "stores_api_key": False,
    }


def _ai_response_cache_key(
    *,
    config: CodexAIConfig,
    prompt: PromptVersion,
    input_json: str,
) -> str:
    payload = {
        "model": config.model,
        "prompt_key": prompt.key,
        "prompt_version": prompt.version,
        "prompt_schema_name": prompt.schema_name,
        "instructions_sha256": hashlib.sha256(prompt.instructions.encode("utf-8")).hexdigest(),
        "input_sha256": hashlib.sha256(input_json.encode("utf-8")).hexdigest(),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _get_ai_response_cache_entry(
    cache_key: str,
    *,
    ttl_seconds: object,
    cache_policy: dict[str, object] | None = None,
) -> dict[str, object] | None:
    cached = _AI_RESPONSE_CACHE.get(cache_key)
    if cached is not None:
        stored_at, payload = cached
        if not (isinstance(ttl_seconds, int) and ttl_seconds > 0 and time.monotonic() - stored_at > ttl_seconds):
            return payload
        _AI_RESPONSE_CACHE.pop(cache_key, None)
    if not cache_policy or cache_policy.get("backend") != "local_json":
        return None
    persistent_payload = _get_local_json_response_cache_entry(cache_key, cache_policy=cache_policy)
    if persistent_payload is not None:
        _AI_RESPONSE_CACHE[cache_key] = (time.monotonic(), _copy_json_dict(persistent_payload))
    return persistent_payload


def _store_ai_response_cache_entry(
    cache_key: str,
    payload: dict[str, object],
    *,
    max_entries: object,
    cache_policy: dict[str, object] | None = None,
) -> None:
    if isinstance(max_entries, int):
        while len(_AI_RESPONSE_CACHE) >= max_entries:
            oldest_key = next(iter(_AI_RESPONSE_CACHE), None)
            if oldest_key is None:
                break
            _AI_RESPONSE_CACHE.pop(oldest_key, None)
    _AI_RESPONSE_CACHE[cache_key] = (time.monotonic(), _copy_json_dict(payload))
    if cache_policy and cache_policy.get("backend") == "local_json":
        _store_local_json_response_cache_entry(cache_key, payload, cache_policy=cache_policy)


def _response_cache_path(cache_key: str, *, cache_policy: dict[str, object]) -> Path | None:
    cache_dir = str(cache_policy.get("cache_dir") or "").strip()
    if not cache_dir:
        return None
    return Path(cache_dir) / f"{cache_key}.json"


def _get_local_json_response_cache_entry(
    cache_key: str,
    *,
    cache_policy: dict[str, object],
) -> dict[str, object] | None:
    cache_path = _response_cache_path(cache_key, cache_policy=cache_policy)
    if cache_path is None:
        return None
    try:
        raw = cache_path.read_text(encoding="utf-8")
    except OSError:
        return None
    max_entry_bytes = cache_policy.get("max_entry_bytes")
    if isinstance(max_entry_bytes, int) and len(raw.encode("utf-8")) > max_entry_bytes:
        return None
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(envelope, dict):
        return None
    stored_at_epoch = envelope.get("stored_at_epoch")
    ttl_seconds = cache_policy.get("ttl_seconds")
    if isinstance(ttl_seconds, int) and ttl_seconds > 0 and isinstance(stored_at_epoch, (int, float)):
        if time.time() - float(stored_at_epoch) > ttl_seconds:
            return None
    payload = envelope.get("payload")
    if not isinstance(payload, dict):
        return None
    return _copy_json_dict(payload)


def _store_local_json_response_cache_entry(
    cache_key: str,
    payload: dict[str, object],
    *,
    cache_policy: dict[str, object],
) -> None:
    cache_path = _response_cache_path(cache_key, cache_policy=cache_policy)
    if cache_path is None:
        return
    envelope = {
        "profile": "webarchiver-ai-provider-persistent-response-cache-entry-v1",
        "cache_key_digest_prefix": cache_key[:16],
        "stored_at_epoch": time.time(),
        "payload": _copy_json_dict(payload),
        "request_input_persisted": False,
        "prompt_text_persisted": False,
        "raw_completion_text_persisted": False,
        "api_key_persisted": False,
    }
    raw = json.dumps(envelope, ensure_ascii=False, sort_keys=True)
    max_entry_bytes = cache_policy.get("max_entry_bytes")
    if isinstance(max_entry_bytes, int) and len(raw.encode("utf-8")) > max_entry_bytes:
        return
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_path.with_suffix(".json.tmp")
        tmp_path.write_text(raw, encoding="utf-8")
        os.replace(tmp_path, cache_path)
    except OSError:
        return


def ai_response_cache_maintenance_profile(
    *,
    cache_dir: str | None = None,
    ttl_seconds: int | None = None,
    max_entry_bytes: int | None = None,
    limit: int = 100,
    apply: bool = False,
) -> dict[str, object]:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    policy = _ai_response_cache_policy()
    effective_cache_dir = cache_dir if cache_dir is not None else str(policy.get("cache_dir") or "")
    effective_ttl_seconds = ttl_seconds if ttl_seconds is not None else policy.get("ttl_seconds")
    effective_max_entry_bytes = max_entry_bytes if max_entry_bytes is not None else policy.get("max_entry_bytes")
    root = Path(str(effective_cache_dir).strip()) if str(effective_cache_dir or "").strip() else None
    now = time.time()
    sample_profiles: list[dict[str, object]] = []
    scanned_count = 0
    valid_count = 0
    expired_count = 0
    corrupt_count = 0
    oversize_count = 0
    deleted_count = 0
    total_bytes = 0
    delete_reason_counts: dict[str, int] = {}
    if root is not None and root.exists() and root.is_dir():
        for path in sorted(root.glob("*.json")):
            scanned_count += 1
            if scanned_count > limit:
                break
            status = "valid"
            reason = "valid"
            size_bytes = 0
            try:
                size_bytes = path.stat().st_size
                total_bytes += size_bytes
                if isinstance(effective_max_entry_bytes, int) and size_bytes > effective_max_entry_bytes:
                    status = "invalid"
                    reason = "oversize"
                    oversize_count += 1
                else:
                    envelope = json.loads(path.read_text(encoding="utf-8"))
                    if not isinstance(envelope, dict) or not isinstance(envelope.get("payload"), dict):
                        status = "invalid"
                        reason = "corrupt"
                        corrupt_count += 1
                    else:
                        stored_at_epoch = envelope.get("stored_at_epoch")
                        if (
                            isinstance(effective_ttl_seconds, int)
                            and effective_ttl_seconds > 0
                            and isinstance(stored_at_epoch, (int, float))
                            and now - float(stored_at_epoch) > effective_ttl_seconds
                        ):
                            status = "invalid"
                            reason = "expired"
                            expired_count += 1
                        else:
                            valid_count += 1
            except (OSError, json.JSONDecodeError):
                status = "invalid"
                reason = "corrupt"
                corrupt_count += 1
            if status == "invalid" and apply:
                try:
                    path.unlink()
                    deleted_count += 1
                    delete_reason_counts[reason] = delete_reason_counts.get(reason, 0) + 1
                except OSError:
                    pass
            sample_profiles.append(
                {
                    "cache_key_digest_prefix": path.stem[:16],
                    "entry_status": status,
                    "reason": reason,
                    "size_bytes": size_bytes,
                }
            )
    return {
        "profile": "webarchiver-ai-provider-local-json-response-cache-maintenance-v1",
        "source": "webarchiver.ai.providers.claude.ai_response_cache_maintenance_profile",
        "backend": "local_json",
        "cache_dir_configured": root is not None,
        "cache_dir_hash_prefix": hashlib.sha256(str(root or "").encode("utf-8")).hexdigest()[:16] if root else None,
        "limit": limit,
        "scanned_entry_count": min(scanned_count, limit),
        "sample_truncated": scanned_count > limit,
        "valid_entry_count": valid_count,
        "expired_entry_count": expired_count,
        "corrupt_entry_count": corrupt_count,
        "oversize_entry_count": oversize_count,
        "total_scanned_bytes": total_bytes,
        "apply": apply,
        "deleted_entry_count": deleted_count,
        "delete_reason_counts": dict(sorted(delete_reason_counts.items())),
        "entry_profiles": sample_profiles,
        "ttl_seconds": effective_ttl_seconds,
        "max_entry_bytes": effective_max_entry_bytes,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "raw_completion_text_returned": False,
        "api_key_returned": False,
        "limitations": [
            "local_json_cache_only",
            "bounded_directory_scan",
            "no_raw_prompt_or_input_returned",
            "not_distributed_cache_invalidation",
            "not_cache_approval_workflow",
        ],
    }


def _ai_response_cache_metadata(
    *,
    cache_policy: dict[str, object],
    cache_key: str,
    cache_hit: bool,
    cache_write: bool,
) -> dict[str, object]:
    return {
        "profile": "webarchiver-ai-provider-response-cache-event-v1",
        "enabled": bool(cache_policy.get("enabled")),
        "scope": cache_policy.get("scope"),
        "backend": cache_policy.get("backend"),
        "cache_hit": cache_hit,
        "cache_write": cache_write,
        "cache_key_digest_prefix": cache_key[:16],
        "max_entries": cache_policy.get("max_entries"),
        "ttl_seconds": cache_policy.get("ttl_seconds"),
        "max_entry_bytes": cache_policy.get("max_entry_bytes"),
        "provider_call_skipped": cache_hit,
        "request_input_returned": False,
        "prompt_text_returned": False,
        "completion_text_returned": False,
        "persistent_cache_entry_persisted": bool(cache_policy.get("backend") == "local_json" and cache_write),
    }


def _copy_json_dict(payload: dict[str, object]) -> dict[str, object]:
    return json.loads(json.dumps(payload))


def _env_bool(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise LLMProviderBudgetError(f"{name} must be boolean")


def _env_csv(name: str) -> set[str]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return set()
    return {item.strip() for item in raw.split(",") if item.strip()}


def _env_positive_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError as exc:
        raise LLMProviderBudgetError(f"{name} must be an integer") from exc
    if value < 1:
        raise LLMProviderBudgetError(f"{name} must be greater than 0")
    return value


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


def _call_responses_with_tools(
    client: Any,
    request_payload: dict[str, object],
    *,
    tool_executor: Any | None,
    max_tool_rounds: int,
) -> Any:
    response = client.responses.create(**request_payload)
    if not request_payload.get("tools"):
        return response
    if tool_executor is None:
        return response
    for _round in range(max_tool_rounds):
        calls = _response_tool_calls(response)
        if not calls:
            return response
        tool_results = []
        for call in calls:
            result = tool_executor(call["name"], call["arguments"])
            tool_results.append(
                {
                    "type": "function_call_output",
                    "call_id": call["call_id"],
                    "output": json.dumps(result, ensure_ascii=False, sort_keys=True, default=str),
                }
            )
        followup_payload = {
            key: value
            for key, value in request_payload.items()
            if key in {"model", "tools", "text", "max_output_tokens"}
        }
        response_id = _response_id(response)
        if response_id is not None:
            followup_payload["previous_response_id"] = response_id
            followup_payload["input"] = tool_results
        else:
            followup_payload["instructions"] = request_payload.get("instructions")
            followup_payload["input"] = [request_payload.get("input"), *tool_results]
        response = client.responses.create(**followup_payload)
    raise LLMProviderOutputError("model exceeded site AI tool round limit")


def _response_tool_calls(response: Any) -> list[dict[str, object]]:
    calls: list[dict[str, object]] = []
    for item in _response_output_items(response):
        kind = _item_value(item, "type")
        if kind not in {"function_call", "tool_call"}:
            continue
        name = _item_value(item, "name") or _item_value(item, "function", "name")
        if not isinstance(name, str) or not name.strip():
            continue
        call_id = _item_value(item, "call_id") or _item_value(item, "id")
        if not isinstance(call_id, str) or not call_id.strip():
            call_id = name
        raw_arguments = _item_value(item, "arguments") or _item_value(item, "function", "arguments") or {}
        calls.append({"call_id": call_id, "name": name, "arguments": _tool_arguments(raw_arguments)})
    return calls


def _response_output_items(response: Any) -> list[Any]:
    output = getattr(response, "output", None)
    if output is None and isinstance(response, dict):
        output = response.get("output")
    return list(output) if isinstance(output, list) else []


def _response_id(response: Any) -> str | None:
    value = getattr(response, "id", None)
    if value is None and isinstance(response, dict):
        value = response.get("id")
    return value if isinstance(value, str) and value.strip() else None


def _item_value(item: Any, *path: str) -> Any:
    value = item
    for key in path:
        if isinstance(value, dict):
            value = value.get(key)
        else:
            value = getattr(value, key, None)
    return value


def _tool_arguments(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, dict) else {}
    return {}


def _pop_ai_call_metadata(payload: dict[str, object]) -> dict[str, object]:
    value = payload.pop(_AI_CALL_METADATA_KEY, None)
    if isinstance(value, dict):
        return value
    return {
        "profile": "openai-responses-ai-call-usage-v1",
        "usage": {},
    }


def _ai_call_metadata(
    response: Any,
    *,
    config: CodexAIConfig,
    prompt: PromptVersion,
    attempt_count: int,
    started_at: float,
    runtime_budget: dict[str, object],
    response_cache: dict[str, object],
) -> dict[str, object]:
    return {
        "profile": "openai-responses-ai-call-usage-v1",
        "model": config.model,
        "prompt_key": prompt.key,
        "prompt_version": prompt.version,
        "prompt_schema_name": prompt.schema_name,
        "attempt_count": attempt_count,
        "duration_ms": max(0, int(round((time.monotonic() - started_at) * 1000))),
        "usage": _response_usage_metadata(response),
        "runtime_budget": runtime_budget,
        "response_cache": response_cache,
    }


def _response_usage_metadata(response: Any) -> dict[str, int]:
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    if usage is None:
        return {}
    keys = (
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "prompt_tokens",
        "completion_tokens",
    )
    result: dict[str, int] = {}
    for key in keys:
        value = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            continue
        result[key] = value
    return result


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


def _generated_spec_validation_error_message(feedback: dict[str, object]) -> str:
    errors = feedback.get("errors")
    error_parts: list[str] = []
    if isinstance(errors, list):
        for error in errors:
            if not isinstance(error, dict):
                continue
            path = str(error.get("path", "root"))
            message = str(error.get("message", ""))
            if path and message:
                error_parts.append(f"{path}: {message}")
    repairs = feedback.get("repair_instructions")
    repair_parts = [str(item) for item in repairs] if isinstance(repairs, list) else []
    sections = ["generated_spec is invalid"]
    if error_parts:
        sections.append("errors: " + "; ".join(error_parts))
    if repair_parts:
        sections.append("repair: " + "; ".join(repair_parts))
    return " | ".join(sections)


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


def _records_for_validation(result: object) -> list[dict]:
    """Return record-shaped payloads extracted from a trial capture result.

    Mirrors the precedence used by run summaries: explicit ``saved_records`` /
    ``records`` first (already record-shaped), then ``structured_fields`` /
    ``fields`` (a single record dict wrapped in a list). Returns ``[]`` when the
    capture did not yield extractable fields so the validation runtime reports
    a 0% fill rate rather than missing evidence.
    """

    if not isinstance(result, dict):
        return []
    for key in ("saved_records", "records"):
        items = result.get(key)
        if isinstance(items, list):
            records = [item for item in items if isinstance(item, dict)]
            if records:
                return records
    for key in ("structured_fields", "fields"):
        record = result.get(key)
        if isinstance(record, dict) and record:
            return [record]
    return [{}]


def _acceptance_status(
    *,
    total: int,
    successes: int,
    failures: int,
    schema_validation_failures: int = 0,
) -> dict[str, str]:
    if total == 0:
        return {"status": "not_evaluated", "reason": "no_trial_urls"}
    if successes == total and schema_validation_failures == 0:
        return {"status": "accepted", "reason": "all_trials_succeeded"}
    if successes == total and schema_validation_failures > 0:
        return {
            "status": "needs_review",
            "reason": "schema_validation_failures",
        }
    if successes > 0 and failures > 0:
        return {"status": "needs_review", "reason": "mixed_trial_results"}
    return {"status": "rejected", "reason": "no_successful_trials"}
