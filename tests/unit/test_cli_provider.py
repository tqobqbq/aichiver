from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_claude_provider import _VALID_GENERATED_SPEC_PAYLOAD
from webarchiver.ai.cli_provider import CliProvider, CliResult, run_codex_exec
from webarchiver.ai.errors import LLMProviderOutputError

_PROFILE = {
    "suggested_script_name": "example",
    "page_types": ["article"],
    "url_patterns": [],
    "list_detail_relationships": [],
    "risk_flags": [],
    "confidence": 0.8,
}
_SAMPLES = [{"url": "https://example.com/article/1"}]

_REFUSAL_SPEC = {
    "decision": "refuse_generation",
    "refusal_reason": "low template repetition",
    "recommended_action": "keep_default_capture",
    "change_plan": {
        "decision": "refuse_generation",
        "reason": "low template repetition",
        "change_type": "refusal",
        "render_impact": "No site AI renderer will be promoted.",
        "rollback_plan": "Continue default capture.",
    },
}


class _FakeRunner:
    def __init__(self, results: list[object]) -> None:
        self.results = list(results)
        self.calls: list[dict[str, object]] = []

    def __call__(
        self,
        *,
        prompt,
        output_schema,
        model,
        profile,
        config_overrides,
        repo_root,
        sandbox,
        env,
        timeout,
    ) -> CliResult:
        self.calls.append(
            {
                "prompt": prompt,
                "output_schema": output_schema,
                "model": model,
                "profile": profile,
                "config_overrides": config_overrides,
                "sandbox": sandbox,
                "env": env,
            }
        )
        item = self.results.pop(0)
        if isinstance(item, CliResult):
            return item
        if isinstance(item, str):
            return CliResult(final_message=item, session_id="sess-1")
        return CliResult(final_message=json.dumps(item), session_id="sess-1")


def test_cli_provider_generate_spec_builds_generated_result() -> None:
    runner = _FakeRunner([_VALID_GENERATED_SPEC_PAYLOAD])
    provider = CliProvider(provider="codex", model="gpt-x", runner=runner)

    result = provider.generate_spec(profile=_PROFILE, samples=_SAMPLES)

    assert result["stage"] == "generate_spec"
    assert result["status"] == "generated_spec"
    assert result["provider"] == "codex"
    assert result["model"] == "gpt-x"
    assert result["lineage"]["transport"] == "cli"
    assert result["ai_call"]["transport"] == "cli"
    assert result["ai_call"]["session_id"] == "sess-1"
    assert result["compiled_script_plan"]["script_name"] == "generated_article_record"
    assert result["prompt"]["schema_name"] == "webarchiver_generated_spec_v1"
    # The agent prompt embeds the schema instructions and the input payload.
    assert "INPUT (JSON)" in runner.calls[0]["prompt"]
    assert runner.calls[0]["sandbox"] == "read-only"


def test_cli_provider_generate_spec_handles_refusal() -> None:
    provider = CliProvider(runner=_FakeRunner([_REFUSAL_SPEC]))

    result = provider.generate_spec(profile=_PROFILE, samples=_SAMPLES)

    assert result["status"] == "refused"
    assert result["refusal"]["reason"] == "low template repetition"
    assert result["refusal"]["recommended_action"] == "keep_default_capture"


def test_cli_provider_rejects_non_json_final_message() -> None:
    provider = CliProvider(runner=_FakeRunner(["this is not json"]))

    with pytest.raises(LLMProviderOutputError, match="non-JSON"):
        provider.generate_spec(profile=_PROFILE, samples=_SAMPLES)


def test_cli_provider_repairs_invalid_spec_then_succeeds() -> None:
    runner = _FakeRunner([{"decision": "not_a_real_decision"}, _REFUSAL_SPEC])
    provider = CliProvider(runner=runner)

    result = provider.generate_spec(profile=_PROFILE, samples=_SAMPLES, max_repair_attempts=1)

    assert result["status"] == "refused"
    assert result["repair_attempts_used"] == 1
    assert len(result["repair_attempts"]) == 1
    # The repair turn fed the prior validation errors back into the agent.
    assert "previous_attempt_validation_errors" in runner.calls[1]["prompt"]


def test_cli_provider_raises_after_exhausting_repairs() -> None:
    provider = CliProvider(runner=_FakeRunner([{"decision": "nope"}]))

    with pytest.raises(LLMProviderOutputError):
        provider.generate_spec(profile=_PROFILE, samples=_SAMPLES, max_repair_attempts=0)


def test_cli_provider_review_site_ai_production_accepts_valid_decision() -> None:
    provider = CliProvider(runner=_FakeRunner([{"decision": "continue", "reason": "stable", "note": "ok"}]))

    decision = provider.review_site_ai_production(summary={"package": {"id": 1}})

    assert decision["decision"] == "continue"


def test_cli_provider_review_site_ai_production_rejects_invalid_decision() -> None:
    provider = CliProvider(runner=_FakeRunner([{"decision": "explode", "reason": "x", "note": "y"}]))

    with pytest.raises(LLMProviderOutputError, match="invalid decision"):
        provider.review_site_ai_production(summary={})


def test_run_codex_exec_builds_expected_argv(monkeypatch, tmp_path) -> None:
    captured: dict[str, object] = {}

    def fake_run(argv, *, input, timeout, env):
        captured["argv"] = argv
        captured["input"] = input
        captured["env"] = env
        out_path = Path(argv[argv.index("--output-last-message") + 1])
        out_path.write_text(json.dumps({"decision": "continue", "reason": "r", "note": "n"}), encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout='{"session_id": "abc-123"}\n', stderr="")

    monkeypatch.setattr("webarchiver.ai.cli_provider.run_process_tree", fake_run)

    result = run_codex_exec(
        prompt="hello",
        output_schema={"type": "object"},
        model="m1",
        profile="p1",
        config_overrides=["model_reasoning_effort=low"],
        repo_root=tmp_path,
        sandbox="read-only",
        env={"WEBARCHIVER_DATABASE_URL": "postgresql://site_ai_agent@db/webarchiver"},
        timeout=5,
    )

    argv = captured["argv"]
    assert argv[:2] == ["codex", "exec"]
    assert argv[argv.index("--cd") + 1] == str(tmp_path)
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    assert "--output-schema" in argv
    assert argv[argv.index("-m") + 1] == "m1"
    assert argv[argv.index("-p") + 1] == "p1"
    assert argv[argv.index("-c") + 1] == "model_reasoning_effort=low"
    assert argv[-1] == "-"
    assert captured["env"]["WEBARCHIVER_DATABASE_URL"] == "postgresql://site_ai_agent@db/webarchiver"
    assert result.session_id == "abc-123"
    assert json.loads(result.final_message)["decision"] == "continue"


def test_cli_provider_agent_env_uses_low_privilege_database_url(monkeypatch) -> None:
    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql://owner:secret@db/webarchiver")
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL", "postgresql://site_ai_agent:pw@db/webarchiver")
    runner = _FakeRunner([{"decision": "continue", "reason": "stable", "note": "ok"}])
    provider = CliProvider(runner=runner)

    provider.review_site_ai_production(summary={"package": {"id": 1}})

    assert runner.calls[0]["env"]["WEBARCHIVER_DATABASE_URL"] == "postgresql://site_ai_agent:pw@db/webarchiver"


def test_cli_provider_agent_env_fails_closed_without_agent_database_url(monkeypatch) -> None:
    monkeypatch.setenv("WEBARCHIVER_DATABASE_URL", "postgresql://owner:secret@db/webarchiver")
    monkeypatch.delenv("WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL", raising=False)
    runner = _FakeRunner([{"decision": "continue", "reason": "stable", "note": "ok"}])
    provider = CliProvider(runner=runner)

    provider.review_site_ai_production(summary={"package": {"id": 1}})

    assert "owner:secret" not in runner.calls[0]["env"]["WEBARCHIVER_DATABASE_URL"]
    assert runner.calls[0]["env"]["WEBARCHIVER_SITE_AI_AGENT_DB_ENV"] == "disabled"


def test_cli_provider_reads_codex_config_overrides(monkeypatch) -> None:
    monkeypatch.setenv("WEBARCHIVER_CODEX_CONFIG_OVERRIDES_JSON", '{"model_reasoning_effort":"low","sandbox_mode":"read-only"}')
    runner = _FakeRunner([{"decision": "continue", "reason": "stable", "note": "ok"}])
    provider = CliProvider(runner=runner)

    provider.review_site_ai_production(summary={"package": {"id": 1}})

    assert runner.calls[0]["config_overrides"] == ["model_reasoning_effort=low", "sandbox_mode=read-only"]


def test_resolve_llm_provider_selects_cli_backend(monkeypatch) -> None:
    from webarchiver.ai.provider_factory import resolve_llm_provider

    assert type(resolve_llm_provider("cli")).__name__ == "CliProvider"
    monkeypatch.setenv("WEBARCHIVER_LLM_BACKEND", "cli")
    assert type(resolve_llm_provider()).__name__ == "CliProvider"


def test_resolve_llm_provider_defaults_to_cli(monkeypatch) -> None:
    from webarchiver.ai.provider_factory import resolve_llm_provider

    monkeypatch.delenv("WEBARCHIVER_LLM_BACKEND", raising=False)
    assert type(resolve_llm_provider()).__name__ == "CliProvider"


def test_resolve_llm_provider_http_backend_uses_claude(monkeypatch) -> None:
    from webarchiver.ai.provider_factory import resolve_llm_provider

    monkeypatch.setenv("WEBARCHIVER_LLM_BACKEND", "http")
    assert type(resolve_llm_provider()).__name__ == "ClaudeProvider"
    assert type(resolve_llm_provider("responses")).__name__ == "ClaudeProvider"
