from __future__ import annotations

import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.ai.codex_config import CodexAIConfig
from webarchiver.ai.prompts import GENERATED_SPEC_PROMPT, SCRIPT_GENERATION_PROMPT
from webarchiver.ai.providers.claude import (
    ClaudeProvider,
    LLMProviderError,
    LLMProviderOutputError,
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
    def __init__(self, payloads: list[dict | str]) -> None:
        self.payloads = list(payloads)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        payload = self.payloads.pop(0)
        if isinstance(payload, str):
            return SimpleNamespace(output_text=payload)
        return SimpleNamespace(output_text=json.dumps(payload))


class _FakeClient:
    def __init__(self, responses: _FakeResponses) -> None:
        self.responses = responses


class _FailingResponses:
    def create(self, **_kwargs):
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
            {"name": "title", "field_type": "string", "required": True, "description": None},
            {"name": "author", "field_type": "string", "required": False, "description": None},
        ],
        "key_fields": ["title"],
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
