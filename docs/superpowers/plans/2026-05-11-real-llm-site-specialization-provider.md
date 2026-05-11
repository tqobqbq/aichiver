# Real LLM Site Specialization Provider Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the heuristic-only generated-script AI provider with a real Codex/OpenAI-compatible Responses API provider that uses existing Codex configuration and returns auditable pipeline evidence.

**Architecture:** Add a small Codex config resolver in `webarchiver.ai`, then make `ClaudeProvider` call an injected OpenAI-compatible Responses client. Keep generated Python constrained to existing template generation, keep tests network-free with fake clients, and expose stronger acceptance evidence through `GeneratedScriptWorkflow`.

**Tech Stack:** Python 3.11, stdlib `tomllib`, OpenAI Python SDK, pytest, existing FastAPI/SQLAlchemy application services.

---

## File Structure

### Create

- `src/webarchiver/ai/codex_config.py` - resolves Codex-compatible model/provider/base URL/API-key settings for AI calls.
- `tests/unit/test_ai_codex_config.py` - config resolver contract tests.
- `tests/unit/test_claude_provider.py` - real provider behavior tests using fake Responses clients.

### Modify

- `pyproject.toml` - add the OpenAI SDK dependency.
- `src/webarchiver/ai/base.py` - keep protocol compatible while documenting real provider payload shape through signatures.
- `src/webarchiver/ai/providers/claude.py` - replace heuristic implementation with real Responses API calls and output validation.
- `src/webarchiver/application/generated_workflow.py` - include provider, pipeline stage, acceptance, and lineage in returned workflow payload.
- `tests/unit/test_generated_workflow.py` - assert acceptance evidence is surfaced by the workflow.
- `tests/unit/test_generated_scripts_api.py` - assert API route preserves staged payload with new fields.
- `docs/operator-quickstart.md` - document provider config and env vars.
- `docs/script-authoring.md` - document generated scripts still use templates and trial governance.
- `docs/external-project-comparison.md` - update AI-generation gap after real provider integration.

### Files That Should Not Change

- Do not modify Alembic migrations.
- Do not generate route packages in this slice.
- Do not add DB tables for prompt/model lineage in this slice.
- Do not run real OpenAI/Codex network calls in unit tests.

---

## Task 1: Codex Config Resolver Tests

**Files:**
- Create: `tests/unit/test_ai_codex_config.py`

- [ ] **Step 1: Write failing resolver tests**

Create `tests/unit/test_ai_codex_config.py`:

```python
from __future__ import annotations

from pathlib import Path

import pytest

from webarchiver.ai.codex_config import (
    CodexAIConfigError,
    resolve_codex_ai_config,
)


def _write_config(path: Path, text: str) -> Path:
    path.write_text(text.strip() + "\n", encoding="utf-8")
    return path


def test_resolve_codex_ai_config_reads_active_responses_provider(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        name = "codex-local"
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        env_key = "CODEX_LOCAL_API_KEY"
        """,
    )
    monkeypatch.setenv("CODEX_LOCAL_API_KEY", "secret-value")

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.model == "gpt-5.5"
    assert config.provider_id == "codex_local"
    assert config.provider_name == "codex-local"
    assert config.base_url == "https://codex-compatible.example/v1"
    assert config.wire_api == "responses"
    assert config.api_key == "secret-value"
    assert config.config_path == config_path


def test_resolve_codex_ai_config_prefers_webarchiver_ai_api_key(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        name = "codex-local"
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        env_key = "CODEX_LOCAL_API_KEY"
        """,
    )
    monkeypatch.setenv("WEBARCHIVER_AI_API_KEY", "preferred-secret")
    monkeypatch.setenv("CODEX_LOCAL_API_KEY", "provider-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.api_key == "preferred-secret"


def test_resolve_codex_ai_config_falls_back_to_openai_api_key(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        name = "codex-local"
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        """,
    )
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    config = resolve_codex_ai_config(config_path=config_path)

    assert config.api_key == "openai-secret"


def test_resolve_codex_ai_config_uses_env_config_path(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "env-config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        """,
    )
    monkeypatch.setenv("WEBARCHIVER_CODEX_CONFIG_PATH", str(config_path))
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    config = resolve_codex_ai_config()

    assert config.config_path == config_path


def test_resolve_codex_ai_config_rejects_missing_config(tmp_path) -> None:
    missing = tmp_path / "missing.toml"

    with pytest.raises(CodexAIConfigError, match="Codex config file not found"):
        resolve_codex_ai_config(config_path=missing)


def test_resolve_codex_ai_config_rejects_missing_active_provider(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "missing_provider"
        """,
    )
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    with pytest.raises(CodexAIConfigError, match="active provider .* not found"):
        resolve_codex_ai_config(config_path=config_path)


def test_resolve_codex_ai_config_rejects_non_responses_provider(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "chat_provider"

        [model_providers.chat_provider]
        base_url = "https://codex-compatible.example/v1"
        wire_api = "chat"
        """,
    )
    monkeypatch.setenv("OPENAI_API_KEY", "openai-secret")

    with pytest.raises(CodexAIConfigError, match="wire_api must be responses"):
        resolve_codex_ai_config(config_path=config_path)


def test_resolve_codex_ai_config_rejects_missing_api_key(tmp_path, monkeypatch) -> None:
    config_path = _write_config(
        tmp_path / "config.toml",
        """
        model = "gpt-5.5"
        model_provider = "codex_local"

        [model_providers.codex_local]
        base_url = "https://codex-compatible.example/v1"
        wire_api = "responses"
        """,
    )
    monkeypatch.delenv("WEBARCHIVER_AI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(CodexAIConfigError, match="API key"):
        resolve_codex_ai_config(config_path=config_path)
```

- [ ] **Step 2: Run resolver tests and verify they fail**

Run:

```bash
pytest tests/unit/test_ai_codex_config.py -q
```

Expected: FAIL because `webarchiver.ai.codex_config` does not exist.

---

## Task 2: Implement Codex Config Resolver

**Files:**
- Create: `src/webarchiver/ai/codex_config.py`
- Test: `tests/unit/test_ai_codex_config.py`

- [ ] **Step 1: Create resolver implementation**

Create `src/webarchiver/ai/codex_config.py`:

```python
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


DEFAULT_CODEX_CONFIG_PATH = Path("/root/.codex/config.toml")


class CodexAIConfigError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class CodexAIConfig:
    model: str
    provider_id: str
    provider_name: str
    base_url: str
    wire_api: str
    api_key: str
    config_path: Path

    def public_lineage(self) -> dict[str, str]:
        return {
            "model": self.model,
            "provider_id": self.provider_id,
            "provider_name": self.provider_name,
            "base_url": self.base_url,
            "wire_api": self.wire_api,
            "config_path": str(self.config_path),
        }


def resolve_codex_ai_config(config_path: str | Path | None = None) -> CodexAIConfig:
    resolved_path = _resolve_config_path(config_path)
    if not resolved_path.exists():
        raise CodexAIConfigError(f"Codex config file not found: {resolved_path}")

    with resolved_path.open("rb") as handle:
        data = tomllib.load(handle)

    model = _required_str(data, "model")
    provider_id = _required_str(data, "model_provider")
    providers = data.get("model_providers")
    if not isinstance(providers, dict):
        raise CodexAIConfigError("model_providers table is missing")

    provider = providers.get(provider_id)
    if not isinstance(provider, dict):
        raise CodexAIConfigError(f"active provider {provider_id!r} not found in model_providers")

    base_url = _required_str(provider, "base_url")
    wire_api = str(provider.get("wire_api") or "").strip()
    if wire_api != "responses":
        raise CodexAIConfigError(f"provider {provider_id!r} wire_api must be responses")

    api_key = _resolve_api_key(provider)
    if not api_key:
        raise CodexAIConfigError(
            "API key is required: set WEBARCHIVER_AI_API_KEY, provider env_key, or OPENAI_API_KEY"
        )

    return CodexAIConfig(
        model=model,
        provider_id=provider_id,
        provider_name=str(provider.get("name") or provider_id),
        base_url=base_url,
        wire_api=wire_api,
        api_key=api_key,
        config_path=resolved_path,
    )


def _resolve_config_path(config_path: str | Path | None) -> Path:
    if config_path is not None:
        return Path(config_path).expanduser().resolve(strict=False)
    env_path = os.environ.get("WEBARCHIVER_CODEX_CONFIG_PATH")
    if env_path:
        return Path(env_path).expanduser().resolve(strict=False)
    return DEFAULT_CODEX_CONFIG_PATH


def _required_str(mapping: dict[str, Any], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CodexAIConfigError(f"{key} is required")
    return value.strip()


def _resolve_api_key(provider: dict[str, Any]) -> str | None:
    explicit = os.environ.get("WEBARCHIVER_AI_API_KEY")
    if explicit:
        return explicit

    env_key = provider.get("env_key")
    if isinstance(env_key, str) and env_key.strip():
        provider_value = os.environ.get(env_key.strip())
        if provider_value:
            return provider_value

    fallback = os.environ.get("OPENAI_API_KEY")
    return fallback or None
```

- [ ] **Step 2: Run resolver tests and verify they pass**

Run:

```bash
pytest tests/unit/test_ai_codex_config.py -q
```

Expected: PASS.

- [ ] **Step 3: Commit resolver tests and implementation**

Run:

```bash
git add src/webarchiver/ai/codex_config.py tests/unit/test_ai_codex_config.py
git commit -m "feat: resolve codex ai provider config"
```

Expected: Commit contains only the resolver and tests.

---

## Task 3: Add Provider Tests With Fake Responses Client

**Files:**
- Create: `tests/unit/test_claude_provider.py`
- Modify later: `src/webarchiver/ai/providers/claude.py`

- [ ] **Step 1: Write failing provider tests**

Create `tests/unit/test_claude_provider.py`:

```python
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.ai.codex_config import CodexAIConfig
from webarchiver.ai.providers.claude import ClaudeProvider, LLMProviderOutputError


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


def _config() -> CodexAIConfig:
    return CodexAIConfig(
        model="gpt-5.5",
        provider_id="codex_local",
        provider_name="codex-local",
        base_url="https://codex-compatible.example/v1",
        wire_api="responses",
        api_key="secret",
        config_path=__import__("pathlib").Path("/tmp/config.toml"),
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
    assert responses.calls[0]["model"] == "gpt-5.5"
    assert responses.calls[0]["text"]["format"]["type"] == "json_schema"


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

    write_script.assert_called_once_with(
        name="generated_example",
        module_capture_transport="webarchiver.capture.requests_capture.fetch_url",
        script_tables=["generated_example_records"],
        extra_logic={
            "article_bias": True,
            "render_label": "generated:generated_example",
        },
    )
    assert result["script_name"] == "generated_example"
    assert result["script_path"] == "/tmp/generated_example.py"
    assert result["generation_plan"]["validation_notes"] == ["uses requests baseline"]
    assert result["lineage"]["model"] == "gpt-5.5"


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
```

- [ ] **Step 2: Run provider tests and verify they fail**

Run:

```bash
pytest tests/unit/test_claude_provider.py -q
```

Expected: FAIL because `ClaudeProvider` does not accept the injected dependencies and `LLMProviderOutputError` does not exist.

---

## Task 4: Implement Real Provider Boundary

**Files:**
- Modify: `pyproject.toml`
- Modify: `src/webarchiver/ai/providers/claude.py`
- Test: `tests/unit/test_claude_provider.py`

- [ ] **Step 1: Add OpenAI SDK dependency**

In `pyproject.toml`, add this dependency inside `[project].dependencies`:

```toml
  "openai>=1.0,<3.0",
```

- [ ] **Step 2: Replace provider implementation**

Replace `src/webarchiver/ai/providers/claude.py` with:

```python
from __future__ import annotations

import json
from typing import Any, Callable

from webarchiver.ai.codex_config import CodexAIConfig, resolve_codex_ai_config
from webarchiver.application.script_generation import generate_script_file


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
        generate_script_file_fn: Callable[..., str] = generate_script_file,
    ) -> None:
        self._config_resolver = config_resolver
        self._client_factory = client_factory or _default_client_factory
        self._generate_script_file = generate_script_file_fn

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
                trial_results.append({"url": url, "success": False, "error_kind": type(exc).__name__, "error": str(exc)})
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
```

- [ ] **Step 3: Run provider tests and verify they pass**

Run:

```bash
pytest tests/unit/test_claude_provider.py -q
```

Expected: PASS.

- [ ] **Step 4: Run resolver and provider tests together**

Run:

```bash
pytest tests/unit/test_ai_codex_config.py tests/unit/test_claude_provider.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit provider boundary**

Run:

```bash
git add pyproject.toml src/webarchiver/ai/providers/claude.py tests/unit/test_claude_provider.py
git commit -m "feat: call codex-compatible responses provider"
```

Expected: Commit includes provider implementation, dependency, and tests.

---

## Task 5: Surface Acceptance Evidence From Workflow

**Files:**
- Modify: `src/webarchiver/application/generated_workflow.py`
- Modify: `tests/unit/test_generated_workflow.py`
- Modify: `tests/unit/test_generated_scripts_api.py`

- [ ] **Step 1: Add failing workflow test for acceptance and lineage passthrough**

Append this test to `tests/unit/test_generated_workflow.py`:

```python
def test_generated_workflow_surfaces_acceptance_and_lineage() -> None:
    provider = MagicMock()
    provider.evaluate.return_value = {
        "provider": "claude",
        "stage": "evaluate",
        "trial_count": 1,
        "successful_trials": 1,
        "failed_trials": 0,
        "trial_results": [{"url": "https://example.com/1", "success": True}],
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
    }
    script = SimpleNamespace(id=7, status=SimpleNamespace(value="trial"))
    workflow = GeneratedScriptWorkflow(
        provider=provider,
        archive_service=MagicMock(),
        analyze_domain_fn=MagicMock(
            return_value={
                "stage": "profile",
                "provider": "claude",
                "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
            }
        ),
        generate_script_fn=MagicMock(
            return_value={
                "stage": "generate",
                "script_path": "/tmp/generated.py",
                "script_name": "generated",
                "lineage": {"model": "gpt-5.5", "provider_id": "codex_local"},
            }
        ),
        register_generated_script_fn=MagicMock(return_value=script),
        get_router_map_fn=MagicMock(return_value={}),
    )

    result = workflow.create_and_optionally_trial(
        MagicMock(),
        samples=[{"url": "https://example.com"}],
        trial_urls=["https://example.com/1"],
    )

    assert result["provider"] == "claude"
    assert result["pipeline_stage"] == "evaluate"
    assert result["acceptance"] == {"status": "accepted", "reason": "all_trials_succeeded"}
    assert result["lineage"] == {"model": "gpt-5.5", "provider_id": "codex_local"}
```

- [ ] **Step 2: Add failing API payload compatibility test**

In `tests/unit/test_generated_scripts_api.py`, update `test_create_generated_script_returns_staged_workflow_payload` staged payload to include the new fields:

```python
    staged = {
        "profile": {"stage": "profile"},
        "generation": {"stage": "generate"},
        "evaluation": {"stage": "evaluate", "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"}},
        "registration": {"script_id": 5, "status": "draft", "router_registered": False, "router_target": None},
        "provider": "claude",
        "pipeline_stage": "evaluate",
        "acceptance": {"status": "accepted", "reason": "all_trials_succeeded"},
        "lineage": {"model": "gpt-5.5"},
    }
```

Keep the existing assertion:

```python
    assert result == staged
```

- [ ] **Step 3: Run workflow/API tests and verify workflow test fails**

Run:

```bash
pytest tests/unit/test_generated_workflow.py tests/unit/test_generated_scripts_api.py -q
```

Expected: FAIL because `GeneratedScriptWorkflow` does not surface `provider`, `pipeline_stage`, `acceptance`, and `lineage`.

- [ ] **Step 4: Update workflow payload**

In `src/webarchiver/application/generated_workflow.py`, replace the final `return` block with:

```python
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
        return {
            "profile": profile,
            "generation": generation,
            "evaluation": evaluation,
            "registration": {
                "script_id": script.id,
                "status": script.status.value,
                "router_registered": bool(apex_domain and router_map.get(apex_domain)),
                "router_target": router_map.get(apex_domain) if apex_domain else None,
            },
            "provider": provider_name,
            "pipeline_stage": "evaluate",
            "acceptance": acceptance,
            "lineage": lineage,
            "script_id": script.id,
            "script_path": generation["script_path"],
            "script_name": generation["script_name"],
            "status": script.status.value,
        }
```

- [ ] **Step 5: Run workflow/API tests and verify they pass**

Run:

```bash
pytest tests/unit/test_generated_workflow.py tests/unit/test_generated_scripts_api.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit workflow payload changes**

Run:

```bash
git add src/webarchiver/application/generated_workflow.py tests/unit/test_generated_workflow.py tests/unit/test_generated_scripts_api.py
git commit -m "feat: surface generated workflow acceptance evidence"
```

Expected: Commit includes workflow and tests.

---

## Task 6: Documentation Updates

**Files:**
- Modify: `docs/operator-quickstart.md`
- Modify: `docs/script-authoring.md`
- Modify: `docs/external-project-comparison.md`

- [ ] **Step 1: Update operator quickstart**

In `docs/operator-quickstart.md`, add this section after the configuration environment variable list:

```markdown
### AI specialization provider

Generated script specialization can use a Codex/OpenAI-compatible Responses API provider.

Configuration:

- `WEBARCHIVER_CODEX_CONFIG_PATH` — optional path to a Codex-compatible `config.toml`; defaults to `/root/.codex/config.toml`
- `WEBARCHIVER_AI_API_KEY` — preferred API key for WebArchiver AI calls
- `OPENAI_API_KEY` — fallback API key if `WEBARCHIVER_AI_API_KEY` is not set

The active model, provider, base URL, and `wire_api = "responses"` are read from the Codex config. API keys are not returned in API payloads or lineage metadata.
```

- [ ] **Step 2: Update script authoring docs**

In `docs/script-authoring.md`, add this paragraph under `AI 生成脚本建议`:

```markdown
AI-generated scripts are produced through a staged provider workflow: profile samples, generate a constrained script plan, write the script through the platform template writer, then evaluate trial URLs. The model does not write arbitrary Python directly to disk in the default path; generated code still enters the existing script/trial governance flow.
```

- [ ] **Step 3: Update external comparison doc**

In `docs/external-project-comparison.md`, replace the visible issue:

```markdown
- `src/webarchiver/ai/providers/claude.py` is still a heuristic stub, not real model integration.
```

with:

```markdown
- `src/webarchiver/ai/providers/claude.py` now calls a Codex/OpenAI-compatible Responses API provider, but prompt/model lineage is still not persisted in dedicated database tables.
```

- [ ] **Step 4: Run documentation tests**

Run:

```bash
pytest tests/unit/test_documentation_baseline.py tests/unit/test_operator_quickstart_doc.py tests/unit/test_script_authoring_doc.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit documentation updates**

Run:

```bash
git add docs/operator-quickstart.md docs/script-authoring.md docs/external-project-comparison.md
git commit -m "docs: document codex llm specialization provider"
```

Expected: Commit includes only documentation updates.

---

## Task 7: Final Verification

**Files:**
- Verify all changed files.

- [ ] **Step 1: Run focused tests**

Run:

```bash
pytest tests/unit/test_ai_codex_config.py tests/unit/test_claude_provider.py tests/unit/test_generated_workflow.py tests/unit/test_generated_scripts_api.py tests/unit/test_documentation_baseline.py tests/unit/test_operator_quickstart_doc.py tests/unit/test_script_authoring_doc.py -q
```

Expected: PASS.

- [ ] **Step 2: Run full suite**

Run:

```bash
pytest -q
```

Expected: PASS.

- [ ] **Step 3: Run compile and diff checks**

Run:

```bash
python3 -m compileall src/webarchiver/ai src/webarchiver/application/generated_workflow.py
git diff --check
```

Expected: both commands exit 0.

- [ ] **Step 4: Confirm no secrets are exposed in code or docs**

Run:

```bash
rg -n "secret-value|preferred-secret|provider-secret|openai-secret|api_key.*[A-Za-z0-9_-]{20,}|OPENAI_API_KEY=.*[A-Za-z0-9_-]" src tests docs pyproject.toml
```

Expected: Only fake test fixture secret strings appear; no real secret values appear.

- [ ] **Step 5: Check worktree status**

Run:

```bash
git status --short
```

Expected: clean except for unrelated pre-existing work that belongs to another branch slice.

If unrelated pre-existing work remains, report it explicitly and do not include it in this provider branch summary.
