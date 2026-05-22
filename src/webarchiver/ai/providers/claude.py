from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass, field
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
    SITE_PROFILE_PROMPT,
)
from webarchiver.extract.runtime import ScriptValidationRuntime
from webarchiver.extract.schemas import ExtractionSchema, ScriptContract
from webarchiver.generated_policy import build_generated_capability_policy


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


logger = logging.getLogger(__name__)

_DEFAULT_MAX_RETRIES = 3
_DEFAULT_BASE_DELAY = 1.0
_DEFAULT_MAX_DELAY = 30.0
_CIRCUIT_BREAKER_THRESHOLD = 5
_CIRCUIT_BREAKER_COOLDOWN = 60.0
_AI_CALL_METADATA_KEY = "__webarchiver_ai_call"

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
    threshold: int = _CIRCUIT_BREAKER_THRESHOLD
    cooldown_seconds: float = _CIRCUIT_BREAKER_COOLDOWN
    _consecutive_failures: int = field(default=0, init=False)
    _last_failure_at: float = field(default=0.0, init=False)
    _state: str = field(default="closed", init=False)

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._state = "closed"

    def record_failure(self) -> None:
        self._consecutive_failures += 1
        self._last_failure_at = time.monotonic()
        if self._consecutive_failures >= self.threshold:
            self._state = "open"
            logger.warning(
                "LLM circuit breaker opened after %d consecutive failures",
                self._consecutive_failures,
            )

    def allow_request(self) -> bool:
        if self._state == "closed":
            return True
        if self._state == "open":
            elapsed = time.monotonic() - self._last_failure_at
            if elapsed >= self.cooldown_seconds:
                self._state = "half_open"
                logger.info("LLM circuit breaker entering half-open state")
                return True
            return False
        return True

    @property
    def state(self) -> str:
        return self._state


class CircuitBreakerOpenError(LLMProviderError):
    pass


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
            payload = self._call_json_response(
                client,
                config=config,
                prompt=GENERATED_SPEC_PROMPT,
                input_payload=input_payload,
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

            compiled_plan = compile_generated_spec_to_script_plan(spec)
            result: dict[str, object] = {
                "provider": "claude",
                "stage": "generate_spec",
                "model": config.model,
                "status": "generated_spec",
                "profile": profile,
                "generated_spec": spec.model_dump(mode="json", exclude_none=True),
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

    def _call_json_response(
        self,
        client: Any,
        *,
        config: CodexAIConfig,
        prompt: PromptVersion,
        input_payload: dict[str, object],
    ) -> dict:
        if not self._circuit_breaker.allow_request():
            raise CircuitBreakerOpenError(
                f"LLM circuit breaker is open (state={self._circuit_breaker.state}), "
                f"failing fast to avoid overwhelming the API"
            )
        max_retries = _resolve_max_retries()
        last_exc: Exception | None = None
        started_at = time.monotonic()
        for attempt in range(max_retries + 1):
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
                result = _parse_json_response(response)
                result[_AI_CALL_METADATA_KEY] = _ai_call_metadata(
                    response,
                    config=config,
                    prompt=prompt,
                    attempt_count=attempt + 1,
                    started_at=started_at,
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
