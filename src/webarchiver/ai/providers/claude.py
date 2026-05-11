from __future__ import annotations

import json
from typing import Any, Callable

from webarchiver.ai.codex_config import CodexAIConfig, resolve_codex_ai_config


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
            instructions=(
                "Analyze these WebArchiver crawler samples. Return only JSON matching the schema. "
                "Identify page types, URL patterns, list-detail relationships, risks, and a safe script name."
            ),
            input_payload={
                "samples": samples,
                "target_site_types": ["forum", "blog", "personal_site"],
            },
            schema_name="webarchiver_site_profile",
            schema={
                "type": "object",
                "additionalProperties": True,
                "required": list(PROFILE_REQUIRED_FIELDS),
                "properties": {
                    "suggested_script_name": {"type": "string"},
                    "page_types": {"type": "array", "items": {"type": "string"}},
                    "url_patterns": {"type": "array"},
                    "list_detail_relationships": {"type": "array"},
                    "risk_flags": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number"},
                },
            },
        )
        _require_fields(payload, PROFILE_REQUIRED_FIELDS)
        return {
            "provider": "claude",
            "stage": "profile",
            "model": config.model,
            "status": "analyzed",
            "samples": len(samples),
            **payload,
            "lineage": config.public_lineage(),
        }

    def generate(self, *, profile: dict, samples: list[dict]) -> dict:
        config = self._config_resolver()
        client = self._client_factory(config)
        plan = self._call_json_response(
            client,
            config=config,
            instructions=(
                "Create a constrained WebArchiver generated-script plan. Return JSON only. "
                "Do not return raw Python source. The runtime will write the script through its template writer."
            ),
            input_payload={"profile": profile, "samples": samples},
            schema_name="webarchiver_script_generation_plan",
            schema={
                "type": "object",
                "additionalProperties": True,
                "required": list(GENERATION_REQUIRED_FIELDS),
                "properties": {
                    "script_name": {"type": "string"},
                    "transport": {"type": "string"},
                    "script_tables": {"type": "array", "items": {"type": "string"}},
                    "render_label": {"type": "string"},
                    "template_hints": {"type": "object"},
                    "validation_notes": {"type": "array", "items": {"type": "string"}},
                },
            },
        )
        _require_fields(plan, GENERATION_REQUIRED_FIELDS)
        template_hints = dict(plan.get("template_hints") or {})
        template_hints["render_label"] = str(plan["render_label"])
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
            "status": "generated",
            "lineage": config.public_lineage(),
        }

    def evaluate(self, *, archive_service, db, script_id: int, trial_urls: list[str] | None) -> dict:
        trial_results: list[dict[str, object]] = []
        successes = 0
        failures = 0
        for url in trial_urls or []:
            try:
                result = archive_service.capture_url_with_script(db, url=url, script_id=script_id)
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
        return {"provider": "claude", "summary": None, "status": "not-implemented"}

    def _call_json_response(
        self,
        client: Any,
        *,
        config: CodexAIConfig,
        instructions: str,
        input_payload: dict[str, object],
        schema_name: str,
        schema: dict[str, object],
    ) -> dict:
        response = client.responses.create(
            model=config.model,
            instructions=instructions,
            input=json.dumps(input_payload, ensure_ascii=False),
            text={
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "schema": schema,
                    "strict": True,
                }
            },
        )
        return _parse_json_response(response)


def _default_client_factory(config: CodexAIConfig):
    from openai import OpenAI

    return OpenAI(api_key=config.api_key, base_url=config.base_url)


def _default_generate_script_file(**kwargs) -> str:
    from webarchiver.application.script_generation import generate_script_file

    return generate_script_file(**kwargs)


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
