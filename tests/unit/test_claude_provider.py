from __future__ import annotations

import json
from pathlib import Path
import sys
import time
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.ai.codex_config import CodexAIConfig
from webarchiver.ai.generated_spec import GeneratedSpecV1
from webarchiver.ai.prompts import GENERATED_SPEC_PROMPT, SCRIPT_GENERATION_PROMPT
from webarchiver.ai.providers.claude import (
    ClaudeProvider,
    CircuitBreakerOpenError,
    LLMProviderBudgetError,
    LLMProviderError,
    LLMProviderOutputError,
    _AI_RESPONSE_CACHE,
    ai_response_cache_maintenance_profile,
    _default_client_factory,
)


REQUESTS_CAPABILITIES = [
    "http_get",
    "html_parse",
    "link_discovery",
    "schema_declaration",
    "render_view",
]


class _FakeResponses:
    def __init__(self, payloads: list[dict | str], usages: list[dict | object | None] | None = None) -> None:
        self.payloads = list(payloads)
        self.usages = list(usages or [])
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        payload = self.payloads.pop(0)
        usage = self.usages.pop(0) if self.usages else None
        if isinstance(payload, str):
            return SimpleNamespace(output_text=payload, usage=usage)
        return SimpleNamespace(output_text=json.dumps(payload), usage=usage)


class _FakeClient:
    def __init__(self, responses: _FakeResponses) -> None:
        self.responses = responses


class _FailingResponses:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def create(self, **_kwargs):
        self.calls.append(_kwargs)
        raise RuntimeError("request failed with api_key=must-not-leak")


def _config() -> CodexAIConfig:
    return CodexAIConfig(
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        api_key="secret",
        config_path=Path("/tmp/config.toml"),
    )


def test_claude_provider_profile_calls_responses_api_and_validates_output() -> None:
    responses = _FakeResponses(
        [
            {
                "provider": "claude",
                "stage": "profile",
                "status": "analyzed",
                "samples": 1,
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [{"kind": "article", "pattern": "/article/{slug}"}],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.74,
            }
        ]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    result = provider.profile(samples=[{"url": "https://example.com/article/1"}])

    assert result["stage"] == "profile"
    assert result["model"] == "gpt-5.5"
    assert result["provider"] == "claude"
    assert result["suggested_script_name"] == "generated_example"
    assert result["prompt"]["key"] == "webarchiver.site_profile"
    assert result["prompt"]["version"] == "2026-05-12.1"
    assert result["prompt"]["schema_name"] == "webarchiver_site_profile"
    assert "site_structure" in result["prompt"]["instructions"]
    assert responses.calls[0]["model"] == "gpt-5.5"
    assert responses.calls[0]["text"]["format"]["type"] == "json_schema"


def test_claude_provider_profile_records_ai_call_usage_without_raw_payloads() -> None:
    responses = _FakeResponses(
        [
            {
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [{"kind": "article", "pattern": "/article/{slug}"}],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.74,
            }
        ],
        usages=[
            {
                "input_tokens": 120,
                "output_tokens": 45,
                "total_tokens": 165,
            }
        ],
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    result = provider.profile(samples=[{"url": "https://example.com/article/1", "html": "<html>raw</html>"}])

    assert result["ai_call"]["profile"] == "openai-responses-ai-call-usage-v1"
    assert result["ai_call"]["model"] == "gpt-5.5"
    assert result["ai_call"]["prompt_key"] == "webarchiver.site_profile"
    assert result["ai_call"]["prompt_version"] == "2026-05-12.1"
    assert result["ai_call"]["prompt_schema_name"] == "webarchiver_site_profile"
    assert result["ai_call"]["attempt_count"] == 1
    assert result["ai_call"]["duration_ms"] >= 0
    assert result["ai_call"]["usage"] == {
        "input_tokens": 120,
        "output_tokens": 45,
        "total_tokens": 165,
    }
    assert result["ai_call"]["runtime_budget"]["profile"] == "webarchiver-ai-provider-runtime-budget-gate-v1"
    assert result["ai_call"]["runtime_budget"]["calls_enabled"] is True
    assert result["ai_call"]["runtime_budget"]["model_allowed"] is True
    assert result["ai_call"]["runtime_budget"]["circuit_breaker"] == {
        "profile": "webarchiver-ai-provider-circuit-breaker-policy-v1",
        "enabled": True,
        "scope": "single_process_provider_instance",
        "failure_threshold": 5,
        "cooldown_seconds": 60.0,
        "state_returned_on_open_error": True,
        "provider_error_text_returned": False,
        "request_input_returned": False,
    }
    assert result["ai_call"]["runtime_budget"]["input_payload_bytes"] > 0
    assert result["ai_call"]["runtime_budget"]["input_payload_returned"] is False
    dumped = json.dumps(result["ai_call"], sort_keys=True)
    assert "raw" not in dumped
    assert "article/1" not in dumped
    assert "secret" not in dumped


def test_claude_provider_runtime_budget_can_disable_provider_calls(monkeypatch) -> None:
    responses = _FakeResponses(
        [
            {
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.74,
            }
        ]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )
    monkeypatch.setenv("WEBARCHIVER_AI_CALLS_ENABLED", "false")

    with pytest.raises(LLMProviderBudgetError) as exc_info:
        provider.profile(samples=[{"url": "https://example.com/article/1", "html": "<html>raw</html>"}])

    assert str(exc_info.value) == "AI provider call blocked by runtime budget: calls_disabled"
    assert responses.calls == []
    assert "raw" not in str(exc_info.value)
    assert "article/1" not in str(exc_info.value)


def test_claude_provider_runtime_budget_enforces_model_allowlist(monkeypatch) -> None:
    responses = _FakeResponses(
        [
            {
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.74,
            }
        ]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )
    monkeypatch.setenv("WEBARCHIVER_AI_ALLOWED_MODELS", "gpt-4.1,gpt-5")

    with pytest.raises(LLMProviderBudgetError) as exc_info:
        provider.profile(samples=[{"url": "https://example.com/article/1"}])

    assert str(exc_info.value) == "AI provider call blocked by runtime budget: model_not_allowed"
    assert responses.calls == []
    assert "gpt-5.5" not in str(exc_info.value)


def test_claude_provider_runtime_budget_enforces_input_payload_size(monkeypatch) -> None:
    responses = _FakeResponses(
        [
            {
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.74,
            }
        ]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )
    monkeypatch.setenv("WEBARCHIVER_AI_MAX_INPUT_BYTES", "8")

    with pytest.raises(LLMProviderBudgetError) as exc_info:
        provider.profile(samples=[{"url": "https://example.com/article/1", "html": "<html>raw</html>"}])

    assert str(exc_info.value) == "AI provider call blocked by runtime budget: input_too_large"
    assert responses.calls == []
    assert "raw" not in str(exc_info.value)
    assert "article/1" not in str(exc_info.value)


def test_claude_provider_runtime_budget_sends_max_output_tokens(monkeypatch) -> None:
    responses = _FakeResponses(
        [
            {
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.74,
            }
        ]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )
    monkeypatch.setenv("WEBARCHIVER_AI_MAX_OUTPUT_TOKENS", "512")

    result = provider.profile(samples=[{"url": "https://example.com/article/1"}])

    assert responses.calls[0]["max_output_tokens"] == 512
    assert result["ai_call"]["runtime_budget"]["max_output_tokens"] == 512
    assert result["ai_call"]["runtime_budget"]["output_token_limit_sent_to_provider"] is True


def test_claude_provider_runtime_budget_rejects_invalid_max_output_tokens(monkeypatch) -> None:
    responses = _FakeResponses(
        [
            {
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.74,
            }
        ]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )
    monkeypatch.setenv("WEBARCHIVER_AI_MAX_OUTPUT_TOKENS", "0")

    with pytest.raises(LLMProviderBudgetError, match="WEBARCHIVER_AI_MAX_OUTPUT_TOKENS must be greater than 0"):
        provider.profile(samples=[{"url": "https://example.com/article/1"}])

    assert responses.calls == []


def test_claude_provider_circuit_breaker_opens_after_configured_failure_threshold(monkeypatch) -> None:
    responses = _FailingResponses()
    monkeypatch.setenv("WEBARCHIVER_AI_MAX_RETRIES", "0")
    monkeypatch.setenv("WEBARCHIVER_AI_CIRCUIT_BREAKER_FAILURE_THRESHOLD", "1")
    monkeypatch.setenv("WEBARCHIVER_AI_CIRCUIT_BREAKER_COOLDOWN_SECONDS", "30")
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderError) as first_error:
        provider.profile(samples=[{"url": "https://example.com/article/1", "html": "<html>raw</html>"}])
    with pytest.raises(CircuitBreakerOpenError) as second_error:
        provider.profile(samples=[{"url": "https://example.com/article/2", "html": "<html>raw</html>"}])

    assert len(responses.calls) == 1
    assert "RuntimeError" in str(first_error.value)
    assert "must-not-leak" not in str(first_error.value)
    assert "open" in str(second_error.value)
    assert "raw" not in str(second_error.value)
    assert "article/2" not in str(second_error.value)


def test_claude_provider_circuit_breaker_can_be_disabled(monkeypatch) -> None:
    responses = _FailingResponses()
    monkeypatch.setenv("WEBARCHIVER_AI_MAX_RETRIES", "0")
    monkeypatch.setenv("WEBARCHIVER_AI_CIRCUIT_BREAKER_FAILURE_THRESHOLD", "1")
    monkeypatch.setenv("WEBARCHIVER_AI_CIRCUIT_BREAKER_ENABLED", "false")
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderError):
        provider.profile(samples=[{"url": "https://example.com/article/1"}])
    with pytest.raises(LLMProviderError):
        provider.profile(samples=[{"url": "https://example.com/article/2"}])

    assert len(responses.calls) == 2


def test_claude_provider_response_cache_reuses_parsed_payload_without_provider_call(monkeypatch) -> None:
    _AI_RESPONSE_CACHE.clear()
    responses = _FakeResponses(
        [
            {
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.74,
            }
        ],
        usages=[{"input_tokens": 20, "output_tokens": 10, "total_tokens": 30}],
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )
    monkeypatch.setenv("WEBARCHIVER_AI_RESPONSE_CACHE_ENABLED", "true")

    first = provider.profile(samples=[{"url": "https://example.com/article/1", "html": "<html>raw</html>"}])
    second = provider.profile(samples=[{"url": "https://example.com/article/1", "html": "<html>raw</html>"}])

    assert len(responses.calls) == 1
    assert first["suggested_script_name"] == "generated_example"
    assert second["suggested_script_name"] == "generated_example"
    assert first["ai_call"]["response_cache"]["cache_hit"] is False
    assert first["ai_call"]["response_cache"]["cache_write"] is True
    assert first["ai_call"]["response_cache"]["provider_call_skipped"] is False
    assert second["ai_call"]["attempt_count"] == 0
    assert second["ai_call"]["usage"] == {}
    assert second["ai_call"]["response_cache"]["cache_hit"] is True
    assert second["ai_call"]["response_cache"]["cache_write"] is False
    assert second["ai_call"]["response_cache"]["provider_call_skipped"] is True
    dumped = json.dumps(second["ai_call"], sort_keys=True)
    assert "raw" not in dumped
    assert "article/1" not in dumped
    assert "secret" not in dumped
    _AI_RESPONSE_CACHE.clear()


def test_claude_provider_local_json_response_cache_survives_memory_clear(monkeypatch, tmp_path) -> None:
    _AI_RESPONSE_CACHE.clear()
    responses = _FakeResponses(
        [
            {
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.74,
            }
        ],
        usages=[{"input_tokens": 20, "output_tokens": 10, "total_tokens": 30}],
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )
    monkeypatch.setenv("WEBARCHIVER_AI_RESPONSE_CACHE_ENABLED", "true")
    monkeypatch.setenv("WEBARCHIVER_AI_RESPONSE_CACHE_BACKEND", "local_json")
    monkeypatch.setenv("WEBARCHIVER_AI_RESPONSE_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("WEBARCHIVER_AI_RESPONSE_CACHE_MAX_ENTRY_BYTES", "65536")

    first = provider.profile(samples=[{"url": "https://example.com/article/1", "html": "<html>raw</html>"}])
    _AI_RESPONSE_CACHE.clear()
    second = provider.profile(samples=[{"url": "https://example.com/article/1", "html": "<html>raw</html>"}])

    assert len(responses.calls) == 1
    assert first["ai_call"]["response_cache"]["backend"] == "local_json"
    assert first["ai_call"]["response_cache"]["persistent_cache_entry_persisted"] is True
    assert second["suggested_script_name"] == "generated_example"
    assert second["ai_call"]["attempt_count"] == 0
    assert second["ai_call"]["response_cache"]["cache_hit"] is True
    assert second["ai_call"]["response_cache"]["provider_call_skipped"] is True
    cache_files = list(tmp_path.glob("*.json"))
    assert len(cache_files) == 1
    persisted = cache_files[0].read_text(encoding="utf-8")
    assert "webarchiver-ai-provider-persistent-response-cache-entry-v1" in persisted
    assert "request_input_persisted" in persisted
    assert "raw_completion_text_persisted" in persisted
    assert "<html>raw</html>" not in persisted
    assert "article/1" not in persisted
    assert "secret" not in persisted
    _AI_RESPONSE_CACHE.clear()


def test_ai_response_cache_maintenance_profiles_and_deletes_invalid_local_entries(tmp_path) -> None:
    now = time.time()
    valid = {
        "profile": "webarchiver-ai-provider-persistent-response-cache-entry-v1",
        "stored_at_epoch": now,
        "payload": {"summary": "kept"},
        "request_input_persisted": False,
        "prompt_text_persisted": False,
        "raw_completion_text_persisted": False,
        "api_key_persisted": False,
    }
    expired = dict(valid, stored_at_epoch=now - 4000, payload={"summary": "old"})
    (tmp_path / (("a" * 64) + ".json")).write_text(json.dumps(valid), encoding="utf-8")
    expired_path = tmp_path / (("b" * 64) + ".json")
    expired_path.write_text(json.dumps(expired), encoding="utf-8")
    corrupt_path = tmp_path / (("c" * 64) + ".json")
    corrupt_path.write_text("{not-json", encoding="utf-8")
    oversize_path = tmp_path / (("d" * 64) + ".json")
    oversize_path.write_text(json.dumps(dict(valid, payload={"summary": "x" * 4096})), encoding="utf-8")

    profile = ai_response_cache_maintenance_profile(
        cache_dir=str(tmp_path),
        ttl_seconds=3600,
        max_entry_bytes=1024,
        limit=10,
        apply=False,
    )

    assert profile["profile"] == "webarchiver-ai-provider-local-json-response-cache-maintenance-v1"
    assert profile["scanned_entry_count"] == 4
    assert profile["valid_entry_count"] == 1
    assert profile["expired_entry_count"] == 1
    assert profile["corrupt_entry_count"] == 1
    assert profile["oversize_entry_count"] == 1
    assert profile["deleted_entry_count"] == 0
    assert expired_path.exists()
    dumped = json.dumps(profile, sort_keys=True)
    assert "cache_dir_hash_prefix" in dumped
    assert str(tmp_path) not in dumped
    assert "api_key" in dumped
    assert "secret" not in dumped

    applied = ai_response_cache_maintenance_profile(
        cache_dir=str(tmp_path),
        ttl_seconds=3600,
        max_entry_bytes=1024,
        limit=10,
        apply=True,
    )

    assert applied["deleted_entry_count"] == 3
    assert applied["delete_reason_counts"] == {"corrupt": 1, "expired": 1, "oversize": 1}
    assert expired_path.exists() is False
    assert corrupt_path.exists() is False
    assert oversize_path.exists() is False


def test_default_client_factory_sets_bounded_timeout(monkeypatch) -> None:
    calls: list[dict] = []

    class FakeOpenAI:
        def __init__(self, **kwargs) -> None:
            calls.append(kwargs)

    fake_module = ModuleType("openai")
    fake_module.OpenAI = FakeOpenAI
    monkeypatch.setitem(sys.modules, "openai", fake_module)
    monkeypatch.delenv("WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS", raising=False)

    _default_client_factory(_config())

    assert calls == [
        {
            "api_key": "secret",
            "base_url": "https://codex-compatible.example/v1",
            "timeout": 20.0,
        }
    ]


def test_default_client_factory_allows_timeout_override(monkeypatch) -> None:
    calls: list[dict] = []

    class FakeOpenAI:
        def __init__(self, **kwargs) -> None:
            calls.append(kwargs)

    fake_module = ModuleType("openai")
    fake_module.OpenAI = FakeOpenAI
    monkeypatch.setitem(sys.modules, "openai", fake_module)
    monkeypatch.setenv("WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS", "3.5")

    _default_client_factory(_config())

    assert calls[0]["timeout"] == 3.5


def test_claude_provider_profile_rejects_invalid_json() -> None:
    responses = _FakeResponses(["not-json"])
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderOutputError, match="valid JSON"):
        provider.profile(samples=[{"url": "https://example.com/article/1"}])


def test_claude_provider_profile_rejects_missing_required_fields() -> None:
    responses = _FakeResponses([{"stage": "profile"}])
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderOutputError, match="suggested_script_name"):
        provider.profile(samples=[{"url": "https://example.com/article/1"}])


def test_claude_provider_wraps_response_request_failures_without_leaking_message() -> None:
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(_FailingResponses()),
    )

    with pytest.raises(LLMProviderError) as exc_info:
        provider.profile(samples=[{"url": "https://example.com/article/1"}])

    assert str(exc_info.value) == "model request failed: RuntimeError"
    assert "must-not-leak" not in str(exc_info.value)


def test_claude_provider_includes_sanitized_request_failure_status_and_code() -> None:
    class _StatusFailingResponses:
        def create(self, **_kwargs):
            exc = RuntimeError("request failed with api_key=must-not-leak")
            exc.status_code = 403
            exc.code = "insufficient_quota"
            raise exc

    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(_StatusFailingResponses()),
    )

    with pytest.raises(LLMProviderError) as exc_info:
        provider.profile(samples=[{"url": "https://example.com/article/1"}])

    assert str(exc_info.value) == "model request failed: RuntimeError status_code=403 code=insufficient_quota"
    assert "must-not-leak" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"suggested_script_name": "  "}, "suggested_script_name must be a non-empty string"),
        ({"page_types": "article"}, "page_types must be a list"),
        ({"url_patterns": "article"}, "url_patterns must be a list"),
        ({"list_detail_relationships": "article"}, "list_detail_relationships must be a list"),
        ({"risk_flags": "none"}, "risk_flags must be a list"),
        ({"confidence": "high"}, "confidence must be a number"),
    ],
)
def test_claude_provider_profile_rejects_invalid_field_types(override: dict, message: str) -> None:
    payload = {
        "suggested_script_name": "generated_example",
        "page_types": ["article"],
        "url_patterns": [],
        "list_detail_relationships": [],
        "risk_flags": [],
        "confidence": 0.74,
    }
    payload.update(override)
    responses = _FakeResponses([payload])
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderOutputError, match=message):
        provider.profile(samples=[{"url": "https://example.com/article/1"}])


def test_claude_provider_generate_uses_generation_plan_and_template_writer() -> None:
    responses = _FakeResponses(
        [
            {
                "script_name": "generated_example",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": ["generated_example_records"],
                "render_label": "generated:generated_example",
                "template_hints": {"article_bias": True},
                "validation_notes": ["uses requests baseline"],
                "requested_capabilities": REQUESTS_CAPABILITIES,
            }
        ]
    )
    write_script = MagicMock(return_value="/tmp/generated_example.py")
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
        generate_script_file_fn=write_script,
    )

    result = provider.generate(
        profile={
            "suggested_script_name": "generated_example",
            "page_types": ["article"],
            "url_patterns": [],
            "list_detail_relationships": [],
            "risk_flags": [],
            "confidence": 0.8,
        },
        samples=[{"url": "https://example.com/article/1"}],
    )

    write_script.assert_called_once()
    extra_logic = write_script.call_args.kwargs["extra_logic"]
    assert write_script.call_args.kwargs["name"] == "generated_example"
    assert write_script.call_args.kwargs["module_capture_transport"] == "webarchiver.capture.requests_capture.fetch_url"
    assert write_script.call_args.kwargs["script_tables"] == ["generated_example_records"]
    assert extra_logic["article_bias"] is True
    assert extra_logic["render_label"] == "generated:generated_example"
    assert extra_logic["capability_policy"] == result["capability_policy"]
    assert result["script_name"] == "generated_example"
    assert result["script_path"] == "/tmp/generated_example.py"
    assert result["generation_plan"]["validation_notes"] == ["uses requests baseline"]
    assert result["generation_plan"]["requested_capabilities"] == REQUESTS_CAPABILITIES
    assert result["capability_policy"]["status"] == "allowed"
    assert result["capability_policy"]["checks"] == {
        "transport_allowed": True,
        "requested_capabilities_supported": True,
        "transport_capabilities_declared": True,
        "script_name_safe": True,
        "script_tables_safe": True,
    }
    assert result["lineage"]["model"] == "gpt-5.5"
    assert result["prompt"]["key"] == "webarchiver.script_generation_plan"
    assert result["prompt"]["version"] == "2026-05-12.3"
    assert result["prompt"]["schema_name"] == "webarchiver_script_generation_plan"
    assert "site_structure" in result["prompt"]["instructions"]
    assert "requested_capabilities" in SCRIPT_GENERATION_PROMPT.response_schema["required"]
    assert "extraction_schema" in SCRIPT_GENERATION_PROMPT.response_schema["properties"]


def test_claude_provider_generate_validates_and_forwards_extraction_schema() -> None:
    responses = _FakeResponses(
        [
            {
                "script_name": "generated_example",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": ["generated_example_records"],
                "render_label": "generated:generated_example",
                "template_hints": {"article_bias": True},
                "validation_notes": ["uses requests baseline"],
                "requested_capabilities": [*REQUESTS_CAPABILITIES, "structured_extraction"],
                "extraction_schema": {
                    "record_type": "article",
                    "fields": [
                        {"name": "title", "field_type": "string", "required": True},
                        {"name": "author", "field_type": "string", "required": False},
                    ],
                    "key_fields": ["title"],
                },
            }
        ]
    )
    write_script = MagicMock(return_value="/tmp/generated_example.py")
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
        generate_script_file_fn=write_script,
    )

    result = provider.generate(
        profile={
            "suggested_script_name": "generated_example",
            "page_types": ["article"],
            "url_patterns": [],
            "list_detail_relationships": [],
            "risk_flags": [],
            "confidence": 0.8,
        },
        samples=[{"url": "https://example.com/article/1"}],
    )

    expected_schema = {
        "record_type": "article",
        "fields": [
            {"name": "title", "field_type": "string", "required": True, "description": None, "confidence_threshold": None, "provenance_selector": None},
            {"name": "author", "field_type": "string", "required": False, "description": None, "confidence_threshold": None, "provenance_selector": None},
        ],
        "key_fields": ["title"],
        "page_type": None,
    }
    write_script.assert_called_once()
    extra_logic = write_script.call_args.kwargs["extra_logic"]
    assert extra_logic["article_bias"] is True
    assert extra_logic["render_label"] == "generated:generated_example"
    assert extra_logic["extraction_schema"] == expected_schema
    assert extra_logic["capability_policy"]["status"] == "allowed"
    assert "structured_extraction" in extra_logic["capability_policy"]["requested_capabilities"]
    assert result["generation_plan"]["extraction_schema"] == expected_schema


def test_claude_provider_generate_spec_calls_responses_api_and_validates_generated_spec() -> None:
    responses = _FakeResponses(
        [
            {
                "site_profile": {
                    "site_name": "Example News",
                    "domains": ["Example.com"],
                    "site_type": "news",
                    "page_types": ["article"],
                    "risk_flags": [],
                    "capture_goals": ["capture article facts"],
                    "confidence": 0.81,
                },
                "route_spec": {
                    "routes": [
                        {
                            "name": "article",
                            "matcher_style": "route_package",
                            "matcher": {"entrypoint": "route_url", "path_prefixes": ["/article/"]},
                            "page_type": "article",
                            "extraction_target": "article_record",
                        }
                    ],
                    "default_route": "article",
                },
                "extraction_spec": {
                    "record_type": "article_record",
                    "fields": [
                        {"name": "url", "field_type": "url", "required": True, "description": "Canonical URL"},
                        {"name": "title", "field_type": "string", "required": True, "description": "Headline"},
                    ],
                    "key_fields": ["url"],
                    "quality_expectations": ["title is present"],
                },
                "save_policy": {
                    "useful_information": ["article title", "canonical URL"],
                    "template_noise": ["navigation", "footer"],
                    "evidence_requirements": ["source URL"],
                    "raw_capture_policy": "optional",
                },
                "action_plan": {
                    "steps": [
                        {"name": "fetch", "capability": "requests_fetch", "description": "Fetch HTML"},
                        {"name": "extract", "capability": "extract_structured", "description": "Extract fields"},
                    ],
                    "fallback_strategy": "python_fallback",
                },
                "capability_policy": {
                    "requested_capabilities": ["requests_fetch", "extract_structured"],
                    "allowed_capabilities": ["requests_fetch", "extract_structured"],
                },
                "python_fallback_script": {
                    "script_name": "example_news_fallback",
                    "reason": "Compiled fallback trial path.",
                },
            }
        ]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    result = provider.generate_spec(
        profile={
            "suggested_script_name": "example_news_fallback",
            "page_types": ["article"],
            "url_patterns": [],
            "list_detail_relationships": [],
            "risk_flags": [],
            "confidence": 0.8,
        },
        samples=[{"url": "https://example.com/article/1"}],
    )

    assert result["stage"] == "generate_spec"
    assert result["status"] == "generated_spec"
    assert result["generated_spec"]["site_profile"]["domains"] == ["example.com"]
    assert result["review_summary"]["route_matcher_styles"] == ["route_package"]
    assert result["compiled_script_plan"]["script_name"] == "example_news_fallback"
    assert result["prompt"]["key"] == "webarchiver.generated_spec_v1"
    assert result["prompt"]["schema_name"] == "webarchiver_generated_spec_v1"
    assert responses.calls[0]["text"]["format"]["name"] == GENERATED_SPEC_PROMPT.schema_name


def test_claude_provider_generate_spec_error_includes_repair_feedback() -> None:
    responses = _FakeResponses(
        [
            {
                "site_profile": {
                    "site_name": "Example News",
                    "domains": ["Example.com"],
                    "site_type": "news",
                    "page_types": ["article"],
                    "risk_flags": [],
                    "capture_goals": ["capture article facts"],
                    "confidence": 0.81,
                },
                "route_spec": {
                    "routes": [
                        {
                            "name": "article",
                            "url_patterns": ["https://example.com/article/*"],
                            "page_type": "article",
                            "extraction_target": "article_record",
                        }
                    ],
                    "default_route": "article",
                },
                "extraction_spec": {
                    "record_type": "article_record",
                    "fields": [
                        {"name": "url", "field_type": "url", "required": True, "description": "Canonical URL"},
                    ],
                    "key_fields": ["url"],
                },
                "save_policy": {
                    "useful_information": [],
                    "template_noise": ["navigation"],
                    "evidence_requirements": ["source URL"],
                    "raw_capture_policy": "optional",
                },
                "action_plan": {
                    "steps": [
                        {
                            "name": "open-listing",
                            "capability": "browser_navigate",
                            "description": "Open the listing page",
                        }
                    ],
                    "fallback_strategy": "manual_review",
                },
                "capability_policy": {
                    "requested_capabilities": ["browser_navigate"],
                    "allowed_capabilities": ["browser_navigate"],
                },
            }
        ]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderOutputError) as exc:
        provider.generate_spec(
            profile={
                "suggested_script_name": "example_news_fallback",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.8,
            },
            samples=[{"url": "https://example.com/article/1"}],
        )

    message = str(exc.value)
    assert "generated_spec is invalid" in message
    assert "save_policy: Value error, save_policy useful_information must include at least one item" in message
    assert "action_plan.steps.0: Value error, browser capability step requires browser_action" in message
    assert "repair: Add save_policy.useful_information with the target facts to preserve." in message
    assert "Add browser_action with tool_name/action/target/acceptance for each browser capability step." in message
    assert exc.value.feedback == {
        "status": "invalid",
        "error_count": 2,
        "errors": [
            {
                "path": "save_policy",
                "message": "Value error, save_policy useful_information must include at least one item",
                "type": "value_error",
            },
            {
                "path": "action_plan.steps.0",
                "message": "Value error, browser capability step requires browser_action",
                "type": "value_error",
            },
        ],
        "repair_instructions": [
            "Add save_policy.useful_information with the target facts to preserve.",
            "Add browser_action with tool_name/action/target/acceptance for each browser capability step.",
        ],
    }


def test_generated_spec_prompt_describes_browser_action_step_contract() -> None:
    assert "browser_action" in GENERATED_SPEC_PROMPT.instructions
    assert "tool_name" in GENERATED_SPEC_PROMPT.instructions
    assert "browser_navigate" in GENERATED_SPEC_PROMPT.instructions
    assert "browser_type" in GENERATED_SPEC_PROMPT.instructions
    assert "browser_screenshot" in GENERATED_SPEC_PROMPT.instructions
    assert "navigate, click, type, wait, scroll, or screenshot" in GENERATED_SPEC_PROMPT.instructions
    assert "observation" in GENERATED_SPEC_PROMPT.instructions
    assert "save_policy" in GENERATED_SPEC_PROMPT.instructions
    assert "template_noise" in GENERATED_SPEC_PROMPT.instructions
    assert "field_quality_expectations" in GENERATED_SPEC_PROMPT.instructions
    assert "evidence_selectors" in GENERATED_SPEC_PROMPT.instructions


def test_generated_spec_prompt_uses_generated_spec_v1_json_schema_for_constrained_output() -> None:
    schema = GENERATED_SPEC_PROMPT.response_schema

    assert schema == GeneratedSpecV1.model_json_schema(mode="validation")
    assert schema["additionalProperties"] is False
    extraction_spec_ref = schema["properties"]["extraction_spec"]["$ref"]
    extraction_spec_name = extraction_spec_ref.rsplit("/", 1)[-1]
    extraction_spec_schema = schema["$defs"][extraction_spec_name]
    assert "field_quality_expectations" in extraction_spec_schema["properties"]
    assert "save_policy" in schema["properties"]
    action_plan_ref = schema["properties"]["action_plan"]["$ref"]
    action_plan_schema = schema["$defs"][action_plan_ref.rsplit("/", 1)[-1]]
    action_step_ref = action_plan_schema["properties"]["steps"]["items"]["$ref"]
    action_step_schema = schema["$defs"][action_step_ref.rsplit("/", 1)[-1]]
    assert "browser_action" in action_step_schema["properties"]
    browser_action_ref = action_step_schema["properties"]["browser_action"]["anyOf"][0]["$ref"]
    browser_action_schema = schema["$defs"][browser_action_ref.rsplit("/", 1)[-1]]
    assert "tool_name" in browser_action_schema["properties"]
    assert "observation" in browser_action_schema["properties"]


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"script_name": "  "}, "script_name must be a non-empty string"),
        ({"transport": ""}, "transport must be a non-empty string"),
        ({"script_tables": "generated_example_records"}, "script_tables must be a list"),
        ({"render_label": ""}, "render_label must be a non-empty string"),
        ({"template_hints": []}, "template_hints must be an object"),
        ({"validation_notes": "ok"}, "validation_notes must be a list"),
    ],
)
def test_claude_provider_generate_rejects_invalid_plan_field_types(override: dict, message: str) -> None:
    plan = {
        "script_name": "generated_example",
        "transport": "webarchiver.capture.requests_capture.fetch_url",
        "script_tables": ["generated_example_records"],
        "render_label": "generated:generated_example",
        "template_hints": {},
        "validation_notes": [],
        "requested_capabilities": REQUESTS_CAPABILITIES,
    }
    plan.update(override)
    responses = _FakeResponses([plan])
    write_script = MagicMock()
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
        generate_script_file_fn=write_script,
    )

    with pytest.raises(LLMProviderOutputError, match=message):
        provider.generate(
            profile={
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.8,
            },
            samples=[{"url": "https://example.com/article/1"}],
        )

    write_script.assert_not_called()


def test_claude_provider_generate_rejects_missing_requested_capabilities() -> None:
    responses = _FakeResponses(
        [
            {
                "script_name": "generated_example",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": ["generated_example_records"],
                "render_label": "generated:generated_example",
                "template_hints": {},
                "validation_notes": [],
            }
        ]
    )
    write_script = MagicMock()
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
        generate_script_file_fn=write_script,
    )

    with pytest.raises(LLMProviderOutputError, match="requested_capabilities"):
        provider.generate(
            profile={
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.8,
            },
            samples=[{"url": "https://example.com/article/1"}],
        )

    write_script.assert_not_called()


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"script_name": "../evil"}, "script_name must be a safe Python identifier"),
        ({"transport": "os.system"}, "transport must be an allowed generated-script transport"),
        ({"script_tables": ["generated_records", "../escape"]}, "script_tables must contain safe Python identifiers"),
        (
            {"requested_capabilities": ["http_get", "filesystem_write"]},
            "unsupported capability: filesystem_write",
        ),
    ],
)
def test_claude_provider_generate_rejects_unsafe_generation_policy(override: dict, message: str) -> None:
    plan = {
        "script_name": "generated_example",
        "transport": "webarchiver.capture.requests_capture.fetch_url",
        "script_tables": ["generated_example_records"],
        "render_label": "generated:generated_example",
        "template_hints": {},
        "validation_notes": [],
        "requested_capabilities": REQUESTS_CAPABILITIES,
    }
    plan.update(override)
    responses = _FakeResponses([plan])
    write_script = MagicMock()
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
        generate_script_file_fn=write_script,
    )

    with pytest.raises(LLMProviderOutputError, match=message):
        provider.generate(
            profile={
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.8,
            },
            samples=[{"url": "https://example.com/article/1"}],
        )

    write_script.assert_not_called()


def test_claude_provider_generate_rejects_invalid_extraction_schema() -> None:
    responses = _FakeResponses(
        [
            {
                "script_name": "generated_example",
                "transport": "webarchiver.capture.requests_capture.fetch_url",
                "script_tables": ["generated_example_records"],
                "render_label": "generated:generated_example",
                "template_hints": {},
                "validation_notes": [],
                "requested_capabilities": [*REQUESTS_CAPABILITIES, "structured_extraction"],
                "extraction_schema": {
                    "record_type": "article",
                    "fields": [{"name": "title", "field_type": "string", "required": True}],
                    "key_fields": ["author"],
                },
            }
        ]
    )
    write_script = MagicMock()
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
        generate_script_file_fn=write_script,
    )

    with pytest.raises(LLMProviderOutputError, match="extraction_schema is invalid"):
        provider.generate(
            profile={
                "suggested_script_name": "generated_example",
                "page_types": ["article"],
                "url_patterns": [],
                "list_detail_relationships": [],
                "risk_flags": [],
                "confidence": 0.8,
            },
            samples=[{"url": "https://example.com/article/1"}],
        )

    write_script.assert_not_called()


def test_claude_provider_summarize_page_calls_responses_api_and_validates_output() -> None:
    responses = _FakeResponses(
        [
            {
                "summary": "A product announcement page describing the launch timeline.",
                "content_type": "article",
                "language": "en",
                "topics": ["launch", "product"],
                "risk_flags": ["marketing_copy"],
                "confidence": 0.82,
            }
        ]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    result = provider.summarize_page(
        {
            "url": "https://example.com/launch",
            "title": "Launch notes",
            "text": "We launched the new product today.",
        }
    )

    assert result["stage"] == "summarize_page"
    assert result["status"] == "summarized"
    assert result["provider"] == "claude"
    assert result["model"] == "gpt-5.5"
    assert result["summary"] == "A product announcement page describing the launch timeline."
    assert result["content_type"] == "article"
    assert result["topics"] == ["launch", "product"]
    assert result["lineage"]["provider_name"] == "codex-local"
    assert result["prompt"]["key"] == "webarchiver.page_summary"
    assert result["prompt"]["version"] == "2026-05-12.1"
    assert result["prompt"]["schema_name"] == "webarchiver_page_summary"
    assert "site_structure" in result["prompt"]["instructions"]
    assert responses.calls[0]["model"] == "gpt-5.5"
    assert responses.calls[0]["text"]["format"]["name"] == "webarchiver_page_summary"
    assert json.loads(responses.calls[0]["input"]) == {
        "snapshot": {
            "url": "https://example.com/launch",
            "title": "Launch notes",
            "text": "We launched the new product today.",
        }
    }


def test_claude_provider_summarize_page_rejects_missing_required_fields() -> None:
    responses = _FakeResponses([{"summary": "Only a summary."}])
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderOutputError, match="content_type"):
        provider.summarize_page({"url": "https://example.com/launch"})


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"summary": ""}, "summary must be a non-empty string"),
        ({"content_type": ""}, "content_type must be a non-empty string"),
        ({"language": ""}, "language must be a non-empty string"),
        ({"topics": "launch"}, "topics must be a list"),
        ({"risk_flags": "none"}, "risk_flags must be a list"),
        ({"confidence": "high"}, "confidence must be a number"),
    ],
)
def test_claude_provider_summarize_page_rejects_invalid_field_types(override: dict, message: str) -> None:
    summary = {
        "summary": "A product announcement page.",
        "content_type": "article",
        "language": "en",
        "topics": ["launch"],
        "risk_flags": [],
        "confidence": 0.82,
    }
    summary.update(override)
    responses = _FakeResponses([summary])
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderOutputError, match=message):
        provider.summarize_page({"url": "https://example.com/launch"})


def test_claude_provider_evaluate_returns_not_evaluated_without_trial_urls() -> None:
    provider = ClaudeProvider(config_resolver=lambda: _config(), client_factory=lambda config: _FakeClient(_FakeResponses([])))

    result = provider.evaluate(archive_service=MagicMock(), db=MagicMock(), script_id=7, trial_urls=None)

    assert result["trial_count"] == 0
    assert result["successful_trials"] == 0
    assert result["failed_trials"] == 0
    assert result["acceptance"] == {"status": "not_evaluated", "reason": "no_trial_urls"}


def test_claude_provider_evaluate_returns_accepted_when_all_trials_capture() -> None:
    archive_service = MagicMock()
    archive_service.capture_url_with_script.side_effect = [
        {"capture_id": 1, "capture_kind": "get"},
        {"status": "trial_captured", "package_id": 3},
    ]
    provider = ClaudeProvider(config_resolver=lambda: _config(), client_factory=lambda config: _FakeClient(_FakeResponses([])))

    result = provider.evaluate(
        archive_service=archive_service,
        db=MagicMock(),
        script_id=7,
        trial_urls=["https://example.com/1", "https://example.com/2"],
    )

    assert result["successful_trials"] == 2
    assert result["failed_trials"] == 0
    assert result["acceptance"]["status"] == "accepted"
    assert archive_service.capture_url_with_script.call_args_list[0].kwargs["use_worker"] is True
    assert archive_service.capture_url_with_script.call_args_list[0].kwargs["include_readability_signal"] is True


def test_claude_provider_evaluate_returns_needs_review_for_mixed_trials() -> None:
    archive_service = MagicMock()
    archive_service.capture_url_with_script.side_effect = [
        {"capture_id": 1, "capture_kind": "get"},
        RuntimeError("boom"),
    ]
    provider = ClaudeProvider(config_resolver=lambda: _config(), client_factory=lambda config: _FakeClient(_FakeResponses([])))

    result = provider.evaluate(
        archive_service=archive_service,
        db=MagicMock(),
        script_id=7,
        trial_urls=["https://example.com/1", "https://example.com/2"],
    )

    assert result["successful_trials"] == 1
    assert result["failed_trials"] == 1
    assert result["acceptance"]["status"] == "needs_review"


def test_claude_provider_evaluate_returns_rejected_when_no_trials_capture() -> None:
    archive_service = MagicMock()
    archive_service.capture_url_with_script.side_effect = [RuntimeError("boom")]
    provider = ClaudeProvider(config_resolver=lambda: _config(), client_factory=lambda config: _FakeClient(_FakeResponses([])))

    result = provider.evaluate(
        archive_service=archive_service,
        db=MagicMock(),
        script_id=7,
        trial_urls=["https://example.com/1"],
    )

    assert result["successful_trials"] == 0
    assert result["failed_trials"] == 1
    assert result["acceptance"]["status"] == "rejected"


_VALID_GENERATED_SPEC_PAYLOAD = {
    "site_profile": {
        "site_name": "Example News",
        "domains": ["Example.com"],
        "site_type": "news",
        "page_types": ["article"],
        "risk_flags": [],
        "capture_goals": ["capture article facts"],
        "confidence": 0.81,
    },
    "route_spec": {
        "routes": [
            {
                "name": "article",
                "matcher_style": "route_package",
                "matcher": {"entrypoint": "route_url", "path_prefixes": ["/article/"]},
                "page_type": "article",
                "extraction_target": "article_record",
            }
        ],
        "default_route": "article",
    },
    "extraction_spec": {
        "record_type": "article_record",
        "fields": [
            {"name": "url", "field_type": "url", "required": True, "description": "Canonical URL"},
            {"name": "title", "field_type": "string", "required": True, "description": "Headline"},
        ],
        "key_fields": ["url"],
        "quality_expectations": ["title is present"],
    },
    "save_policy": {
        "useful_information": ["article title", "canonical URL"],
        "template_noise": ["navigation", "footer"],
        "evidence_requirements": ["source URL"],
        "raw_capture_policy": "optional",
    },
    "action_plan": {
        "steps": [
            {"name": "fetch", "capability": "requests_fetch", "description": "Fetch HTML"},
            {"name": "extract", "capability": "extract_structured", "description": "Extract fields"},
        ],
        "fallback_strategy": "python_fallback",
    },
    "capability_policy": {
        "requested_capabilities": ["requests_fetch", "extract_structured"],
        "allowed_capabilities": ["requests_fetch", "extract_structured"],
    },
    "python_fallback_script": {
        "script_name": "example_news_fallback",
        "reason": "Compiled fallback trial path.",
    },
}


def _invalid_save_policy_spec() -> dict:
    """Mirror the valid spec but with an empty ``save_policy.useful_information``
    list, which trips the spec-level cross-field validator."""

    payload = json.loads(json.dumps(_VALID_GENERATED_SPEC_PAYLOAD))
    payload["save_policy"]["useful_information"] = []
    return payload


def _profile_for_repair_tests() -> dict:
    return {
        "suggested_script_name": "example_news_fallback",
        "page_types": ["article"],
        "url_patterns": [],
        "list_detail_relationships": [],
        "risk_flags": [],
        "confidence": 0.8,
    }


def test_claude_provider_generate_spec_retries_with_repair_feedback_when_validation_fails() -> None:
    """When ``max_repair_attempts > 0`` the provider must re-call the LLM with
    the previous attempt's validation errors so the model can fix its own output."""

    responses = _FakeResponses([_invalid_save_policy_spec(), _VALID_GENERATED_SPEC_PAYLOAD])
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    result = provider.generate_spec(
        profile=_profile_for_repair_tests(),
        samples=[{"url": "https://example.com/article/1"}],
        max_repair_attempts=2,
    )

    assert result["status"] == "generated_spec"
    assert result["stage"] == "generate_spec"
    assert "repair_attempts" in result
    assert len(result["repair_attempts"]) == 1
    failed_attempt = result["repair_attempts"][0]
    assert failed_attempt["attempt"] == 1
    assert failed_attempt["status"] == "invalid"
    assert failed_attempt["error_count"] == 1
    # The successful call is the second LLM call; the model must have seen the
    # first attempt's validation errors so it knows what to fix.
    assert len(responses.calls) == 2
    second_input = json.loads(responses.calls[1]["input"])
    assert "previous_attempt_validation_errors" in second_input
    assert second_input["previous_attempt_validation_errors"][0]["attempt"] == 1
    assert second_input["previous_attempt_validation_errors"][0]["errors"][0]["path"] == "save_policy"
    assert result["repair_attempts_used"] == 1


def test_claude_provider_generate_spec_raises_when_all_repair_attempts_fail() -> None:
    """After ``max_repair_attempts`` consecutive validation failures the provider
    must surface a final ``LLMProviderOutputError`` carrying the cumulative feedback."""

    responses = _FakeResponses(
        [_invalid_save_policy_spec(), _invalid_save_policy_spec(), _invalid_save_policy_spec()]
    )
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderOutputError) as exc:
        provider.generate_spec(
            profile=_profile_for_repair_tests(),
            samples=[{"url": "https://example.com/article/1"}],
            max_repair_attempts=2,
        )

    # 1 initial + 2 retries == 3 LLM calls
    assert len(responses.calls) == 3
    feedback = exc.value.feedback or {}
    assert feedback.get("repair_attempts_used") == 2
    repair_attempts = feedback.get("repair_attempts") or []
    assert [att["attempt"] for att in repair_attempts] == [1, 2, 3]


def test_claude_provider_generate_spec_without_repair_preserves_default_no_retry() -> None:
    """``max_repair_attempts=0`` (the default) must keep the existing behavior:
    raise on the first validation failure with no retry."""

    responses = _FakeResponses([_invalid_save_policy_spec(), _VALID_GENERATED_SPEC_PAYLOAD])
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    with pytest.raises(LLMProviderOutputError):
        provider.generate_spec(
            profile=_profile_for_repair_tests(),
            samples=[{"url": "https://example.com/article/1"}],
        )

    assert len(responses.calls) == 1  # no retry attempted


def test_claude_provider_evaluate_with_extraction_schema_attaches_validation_report() -> None:
    """When ``extraction_schema`` is provided, each successful trial result must
    include a ``script_validation_report`` so the AI repair loop and reviewer
    scorecards can see *which fields* the script actually populated."""

    archive_service = MagicMock()
    archive_service.capture_url_with_script.side_effect = [
        {
            "capture_kind": "get",
            "capture_id": 101,
            "status": "captured",
            "structured_fields": {"url": "https://example.com/a/1", "title": "Article One"},
        }
    ]
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(_FakeResponses([])),
    )

    result = provider.evaluate(
        archive_service=archive_service,
        db=MagicMock(),
        script_id=7,
        trial_urls=["https://example.com/a/1"],
        extraction_schema={
            "record_type": "article",
            "fields": [
                {"name": "url", "field_type": "url", "required": True},
                {"name": "title", "field_type": "string", "required": True},
                {"name": "body", "field_type": "text", "required": True},
            ],
            "key_fields": ["url", "title", "body"],
        },
    )

    assert result["successful_trials"] == 1
    trial = result["trial_results"][0]
    assert trial["success"] is True
    assert "script_validation_report" in trial
    fill_rate = trial["script_validation_report"]["field_fill_rate"]
    assert fill_rate["url"] == 1.0
    assert fill_rate["title"] == 1.0
    assert fill_rate["body"] == 0.0
    assert trial["failed_schema_fields"] == ["body"]


def test_claude_provider_evaluate_without_extraction_schema_does_not_attach_validation() -> None:
    """Back-compat: when no schema is provided the trial payload is unchanged."""

    archive_service = MagicMock()
    archive_service.capture_url_with_script.side_effect = [
        {"capture_kind": "get", "capture_id": 1, "status": "captured"}
    ]
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(_FakeResponses([])),
    )

    result = provider.evaluate(
        archive_service=archive_service,
        db=MagicMock(),
        script_id=7,
        trial_urls=["https://example.com/x"],
    )

    trial = result["trial_results"][0]
    assert "script_validation_report" not in trial
    assert "failed_schema_fields" not in trial


def test_claude_provider_evaluate_with_extraction_schema_handles_missing_records() -> None:
    """Trials that succeed at capture but yield no extracted records must still
    receive a validation report so reviewers see ``field_fill_rate == 0`` rather
    than missing evidence."""

    archive_service = MagicMock()
    archive_service.capture_url_with_script.side_effect = [
        {"capture_kind": "get", "capture_id": 11, "status": "captured"}
    ]
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(_FakeResponses([])),
    )

    result = provider.evaluate(
        archive_service=archive_service,
        db=MagicMock(),
        script_id=7,
        trial_urls=["https://example.com/y"],
        extraction_schema={
            "record_type": "article",
            "fields": [
                {"name": "url", "field_type": "url", "required": True},
                {"name": "title", "field_type": "string", "required": True},
            ],
            "key_fields": ["url", "title"],
        },
    )

    trial = result["trial_results"][0]
    assert "script_validation_report" in trial
    assert trial["script_validation_report"]["field_fill_rate"] == {"url": 0.0, "title": 0.0}
    assert trial["failed_schema_fields"] == ["url", "title"]


def test_claude_provider_evaluate_schema_validation_failure_marks_acceptance_needs_review() -> None:
    """All trials capture successfully, but schema fields are missing -> the
    overall acceptance must downgrade from ``accepted`` to ``needs_review`` so
    operators can re-run with prompt repair / browser escalation."""

    archive_service = MagicMock()
    archive_service.capture_url_with_script.side_effect = [
        {
            "capture_kind": "get",
            "capture_id": 1,
            "status": "captured",
            "structured_fields": {"url": "https://example.com/a/1"},  # missing title
        }
    ]
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(_FakeResponses([])),
    )

    result = provider.evaluate(
        archive_service=archive_service,
        db=MagicMock(),
        script_id=7,
        trial_urls=["https://example.com/a/1"],
        extraction_schema={
            "record_type": "article",
            "fields": [
                {"name": "url", "field_type": "url", "required": True},
                {"name": "title", "field_type": "string", "required": True},
            ],
            "key_fields": ["url", "title"],
        },
    )

    assert result["successful_trials"] == 1
    assert result["failed_trials"] == 0
    assert result["acceptance"] == {
        "status": "needs_review",
        "reason": "schema_validation_failures",
    }


def test_claude_provider_generate_spec_passes_previous_evaluation_failures_into_input_payload() -> None:
    """``previous_evaluation_failures`` must reach the LLM input so the next
    generate_spec call can take *trial outcomes* into account, not just spec
    validation errors. Operators (or a workflow-level retry loop) supply this
    parameter to close the AI-keeps-getting-better feedback loop."""

    responses = _FakeResponses([_VALID_GENERATED_SPEC_PAYLOAD])
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(responses),
    )

    feedback = [
        {
            "cycle": 1,
            "trial_count": 3,
            "schema_failed_trial_count": 2,
            "failed_schema_fields": ["title", "body"],
            "summary": "title and body extractors selected wrong DOM region",
        }
    ]
    result = provider.generate_spec(
        profile=_profile_for_repair_tests(),
        samples=[{"url": "https://example.com/article/1"}],
        previous_evaluation_failures=feedback,
    )

    assert result["status"] == "generated_spec"
    assert len(responses.calls) == 1
    input_payload = json.loads(responses.calls[0]["input"])
    assert input_payload["previous_evaluation_failures"] == feedback


def test_claude_provider_generate_spec_rejects_non_list_previous_evaluation_failures() -> None:
    provider = ClaudeProvider(
        config_resolver=lambda: _config(),
        client_factory=lambda config: _FakeClient(_FakeResponses([])),
    )
    with pytest.raises(ValueError):
        provider.generate_spec(
            profile=_profile_for_repair_tests(),
            samples=[{"url": "https://example.com/article/1"}],
            previous_evaluation_failures="not-a-list",  # type: ignore[arg-type]
        )
