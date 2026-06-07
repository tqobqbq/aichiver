"""Local CLI-agent LLM provider.

Runs the on-machine agent CLI (``codex exec`` by default) with a JSON-Schema
``--output-schema`` instead of calling a model API directly. WebArchiver owns no
provider token, base URL, or tool loop here — the CLI uses its own machine
configuration (``~/.codex/config.toml``), overridable via flags/env. The agent's
schema-validated final message is parsed and validated against the same
``GeneratedSpecV1`` contract the HTTP provider uses, so this is a drop-in.

The subprocess boundary is injected (``runner``) so unit tests never spawn a real
agent; see tests/unit/test_cli_provider.py.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from webarchiver.ai.errors import LLMProviderOutputError
from webarchiver.ai.generated_spec import GeneratedSpecV1, generated_spec_validation_feedback
from webarchiver.ai.prompts import GENERATED_SPEC_PROMPT, SITE_AI_PRODUCTION_REVIEW_PROMPT, PromptVersion
from webarchiver.ai.spec_result import build_generated_spec_result
from webarchiver.ai.cli_runtime import (
    append_codex_config_flags,
    build_claude_argv,
    claude_permission_mode,
    codex_config_overrides,
    parse_claude_result,
    run_process_tree,
    site_ai_agent_env,
)

DEFAULT_TIMEOUT_SECONDS = 120.0
_PRODUCTION_REVIEW_DECISIONS = {"continue", "freeze_and_rewrite", "request_human_review", "update_notes"}


class CliProviderError(LLMProviderOutputError):
    """The CLI agent failed to produce a usable structured result."""


@dataclass(frozen=True, slots=True)
class CliResult:
    """The schema-constrained final message from one agent invocation."""

    final_message: str
    session_id: str | None = None
    returncode: int = 0


class CliRunner(Protocol):
    def __call__(
        self,
        *,
        prompt: str,
        output_schema: dict[str, Any],
        model: str | None,
        profile: str | None,
        config_overrides: list[str],
        repo_root: Path,
        sandbox: str,
        env: dict[str, str],
        timeout: float,
    ) -> CliResult: ...


@dataclass(frozen=True, slots=True)
class _Invocation:
    payload: dict[str, Any]
    ai_call: dict[str, Any]


def run_codex_exec(
    *,
    prompt: str,
    output_schema: dict[str, Any],
    model: str | None,
    profile: str | None,
    config_overrides: list[str],
    repo_root: Path,
    sandbox: str,
    env: dict[str, str],
    timeout: float,
) -> CliResult:
    """Default runner: ``codex exec`` with a JSON-Schema-constrained final message."""
    with tempfile.TemporaryDirectory(prefix="wa-siteai-cli-") as tmp:
        schema_path = Path(tmp) / "schema.json"
        out_path = Path(tmp) / "final.json"
        schema_path.write_text(json.dumps(output_schema, ensure_ascii=False), encoding="utf-8")
        argv = [
            "codex", "exec",
            "--cd", str(repo_root),
            "--sandbox", sandbox,
            "--output-schema", str(schema_path),
            "--output-last-message", str(out_path),
            "--json",
        ]
        if model:
            argv += ["-m", model]
        if profile:
            argv += ["-p", profile]
        append_codex_config_flags(argv, config_overrides)
        argv += ["-"]
        proc = run_process_tree(argv, input=prompt, timeout=timeout, env=env)
        final = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
    if not final.strip():
        raise CliProviderError(
            f"codex exec produced no final message (rc={proc.returncode}): {proc.stderr.strip()[:500]}"
        )
    return CliResult(final_message=final, session_id=_session_id_from_events(proc.stdout), returncode=proc.returncode)


def run_claude_exec(
    *,
    prompt: str,
    output_schema: dict[str, Any],
    model: str | None,
    profile: str | None,
    config_overrides: list[str],
    repo_root: Path,
    sandbox: str,
    env: dict[str, str],
    timeout: float,
) -> CliResult:
    """Claude Code one-shot runner (peer of :func:`run_codex_exec`) for structured calls."""
    _ = (profile, config_overrides)  # codex-specific; Claude is configured by its own CLI
    with tempfile.TemporaryDirectory(prefix="wa-siteai-claude-") as tmp:
        schema_path = Path(tmp) / "schema.json"
        schema_path.write_text(json.dumps(output_schema, ensure_ascii=False), encoding="utf-8")
        argv = build_claude_argv(
            schema_path=str(schema_path),
            permission_mode=claude_permission_mode(sandbox),
            model=model,
        )
        proc = run_process_tree(argv, input=prompt, timeout=timeout, env=env, cwd=str(repo_root))
        final, session_id = parse_claude_result(proc.stdout)
    if final is None:
        raise CliProviderError(
            f"claude exec produced no final message (rc={proc.returncode}): {proc.stderr.strip()[:500]}"
        )
    return CliResult(final_message=final, session_id=session_id, returncode=proc.returncode)


def _default_runner(provider: str | None) -> CliRunner:
    return run_claude_exec if (provider or "").strip().lower() == "claude" else run_codex_exec


def _session_id_from_events(stdout: str) -> str | None:
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        for key in ("session_id", "thread_id", "conversation_id"):
            value = event.get(key) if isinstance(event, dict) else None
            if isinstance(value, str) and value:
                return value
    return None


class CliProvider:
    """Provider backed by a local agent CLI (default ``codex``)."""

    def __init__(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        codex_profile: str | None = None,
        repo_root: str | Path | None = None,
        sandbox: str = "read-only",
        runner: CliRunner | None = None,
        timeout: float | None = None,
    ) -> None:
        self.provider = (provider or os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER") or "codex").strip()
        self.model = (model if model is not None else os.environ.get("WEBARCHIVER_CODEX_MODEL", "")).strip() or None
        self.codex_profile = (
            codex_profile if codex_profile is not None else os.environ.get("WEBARCHIVER_CODEX_PROFILE", "")
        ).strip() or None
        self.codex_config_overrides = codex_config_overrides()
        self.repo_root = Path(repo_root or os.environ.get("WEBARCHIVER_LLM_CLI_ROOT") or Path.cwd())
        self.sandbox = sandbox
        self.timeout = float(timeout or os.environ.get("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS") or DEFAULT_TIMEOUT_SECONDS)
        self._runner: CliRunner = runner or _default_runner(self.provider)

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
        if isinstance(max_repair_attempts, bool) or max_repair_attempts < 0:
            raise ValueError("max_repair_attempts must be >= 0")
        previous_attempt_errors: list[dict[str, object]] = []
        repair_attempts: list[dict[str, object]] = []
        for attempt_index in range(max_repair_attempts + 1):
            input_payload: dict[str, object] = {"profile": profile, "samples": samples}
            if previous_attempt_errors:
                input_payload["previous_attempt_validation_errors"] = previous_attempt_errors
            if previous_evaluation_failures:
                input_payload["previous_evaluation_failures"] = list(previous_evaluation_failures)
            if rewrite_context:
                input_payload["rewrite_context"] = rewrite_context
            if site_ai_context:
                input_payload["site_ai_context"] = site_ai_context
            invocation = self._invoke(GENERATED_SPEC_PROMPT, input_payload)
            try:
                spec = GeneratedSpecV1.model_validate(invocation.payload)
            except ValidationError as exc:
                feedback = generated_spec_validation_feedback(exc)
                repair_attempts.append(
                    {
                        "attempt": attempt_index + 1,
                        "status": str(feedback.get("status", "invalid")),
                        "error_count": int(feedback.get("error_count", 0) or 0),
                        "errors": list(feedback.get("errors") or []),
                        "repair_instructions": list(feedback.get("repair_instructions") or []),
                    }
                )
                if attempt_index >= max_repair_attempts:
                    final_feedback = dict(feedback)
                    if max_repair_attempts > 0:
                        final_feedback["repair_attempts"] = repair_attempts
                        final_feedback["repair_attempts_used"] = attempt_index
                    raise LLMProviderOutputError(
                        f"CLI generate_spec output failed GeneratedSpecV1 validation: {feedback.get('errors')}",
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
            result = build_generated_spec_result(
                spec,
                provider=self.provider,
                model=self.model or "cli-default",
                profile=profile,
                lineage=self.public_lineage(),
                ai_call=invocation.ai_call,
            )
            if repair_attempts:
                result["repair_attempts"] = repair_attempts
                result["repair_attempts_used"] = attempt_index
            return result
        raise LLMProviderOutputError("generate_spec exhausted repair attempts without resolution")

    def review_site_ai_production(self, *, summary: dict[str, object]) -> dict[str, object]:
        invocation = self._invoke(SITE_AI_PRODUCTION_REVIEW_PROMPT, summary)
        decision = str(invocation.payload.get("decision") or "").strip().lower()
        if decision not in _PRODUCTION_REVIEW_DECISIONS:
            raise LLMProviderOutputError("site AI production review returned invalid decision")
        return invocation.payload

    def public_lineage(self) -> dict[str, str]:
        return {
            "provider": self.provider,
            "transport": "cli",
            "model": self.model or "cli-default",
            "codex_profile": self.codex_profile or "",
            "repo_root": str(self.repo_root),
        }

    def _invoke(self, prompt: PromptVersion, input_payload: dict[str, object]) -> _Invocation:
        input_json = json.dumps(input_payload, ensure_ascii=False)
        full_prompt = (
            f"{prompt.instructions}\n\n"
            f"INPUT (JSON):\n{input_json}\n\n"
            "Return only the final JSON object that conforms to the required output schema."
        )
        started_at = time.monotonic()
        cli_result = self._runner(
            prompt=full_prompt,
            output_schema=prompt.response_schema,
            model=self.model,
            profile=self.codex_profile,
            config_overrides=self.codex_config_overrides,
            repo_root=self.repo_root,
            sandbox=self.sandbox,
            env=site_ai_agent_env(),
            timeout=self.timeout,
        )
        try:
            payload = json.loads(cli_result.final_message)
        except (json.JSONDecodeError, TypeError) as exc:
            raise LLMProviderOutputError(
                f"CLI returned a non-JSON final message: {cli_result.final_message[:300]!r}"
            ) from exc
        if not isinstance(payload, dict):
            raise LLMProviderOutputError("CLI final message was not a JSON object")
        ai_call = {
            "provider": self.provider,
            "transport": "cli",
            "schema_name": prompt.schema_name,
            "session_id": cli_result.session_id,
            "returncode": cli_result.returncode,
            "duration_ms": int((time.monotonic() - started_at) * 1000),
        }
        return _Invocation(payload=payload, ai_call=ai_call)
