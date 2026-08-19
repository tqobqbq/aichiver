from __future__ import annotations

import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
import aichiver.site_ai.authoring.agents.codex.home as codex_home_module
from aichiver.site_ai.authoring.generation import constraints as generation_constraints
from aichiver.site_ai.authoring.generation import errors as generation_errors
from aichiver.site_ai.authoring.generation import flow as agent_generation
from aichiver.site_ai.authoring.generation import prompt_routing
from aichiver.site_ai.authoring.generation import prompts as generation_prompts
from aichiver.site_ai.authoring.generation import provider as generation_provider
from aichiver.site_ai.authoring.generation import target_selection
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV


_TEST_AUTHORING_CGROUP_ROOT = Path("/__aichiver_test_authoring_cgroup__")
def test_provider_resolution_preserves_codex_and_claude(monkeypatch) -> None:
    monkeypatch.delenv("AICHIVER_LLM_CLI_PROVIDER", raising=False)
    assert generation_provider.resolve_cli_provider_name() == "codex"
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", " CLAUDE ")
    assert generation_provider.resolve_cli_provider_name() == "claude"


def test_unknown_provider_fails_closed() -> None:
    with pytest.raises(generation_errors.AgentGenerationError, match="unsupported"):
        generation_provider.resolve_agent_turn("unknown")


def test_agent_generation_failure_accessor_rejects_unsealed_metrics_spoof() -> None:
    error = generation_errors.AgentGenerationError(
        "dynamic secret",
        metrics={
            "generation_failure": {
                "profile": "aichiver-site-ai-generation-failure-v1",
                "phase": "provider_turn",
                "action": "transport_error",
            }
        },
    )
    assert generation_errors.agent_generation_failure_projection(error) is None


def test_default_authoring_prompt_routes_only_validation_feedback_to_compact_profile() -> (
    None
):
    select = prompt_routing.effective_authoring_prompt

    assert (
        select(
            provider="codex",
            build_prompt=generation_prompts.AUTONOMOUS_BUILD_PROMPT,
            context=None,
        )
        is generation_prompts.AUTONOMOUS_BUILD_PROMPT
    )
    assert (
        select(
            provider="codex",
            build_prompt=generation_prompts.AUTONOMOUS_BUILD_PROMPT,
            context={"review_instruction": "repair the reviewed candidate"},
        )
        is generation_prompts.AUTONOMOUS_BUILD_PROMPT
    )
    assert (
        select(
            provider="codex",
            build_prompt=generation_prompts.AUTONOMOUS_BUILD_PROMPT,
            context={"validation_summary": {}},
        )
        is generation_prompts.VALIDATION_REVISION_PROMPT
    )
    assert (
        select(
            provider="codex",
            build_prompt=generation_prompts.AUTONOMOUS_BUILD_PROMPT,
            context={
                "review_instruction": "preserve the human-requested behavior",
                "validation_summary": {"issues": []},
            },
        )
        is generation_prompts.VALIDATION_REVISION_PROMPT
    )


def test_authoring_prompt_routing_preserves_claude_wire_and_custom_prompts() -> None:
    select = prompt_routing.effective_authoring_prompt

    assert (
        select(
            provider="claude",
            build_prompt=generation_prompts.AUTONOMOUS_BUILD_PROMPT,
            context={"review_instruction": "repair the reviewed candidate"},
        )
        is generation_prompts.CLAUDE_AUTONOMOUS_BUILD_PROMPT
    )
    assert (
        select(
            provider="claude",
            build_prompt=generation_prompts.AUTONOMOUS_BUILD_PROMPT,
            context={"validation_summary": {"status": "failed"}},
        )
        is generation_prompts.CLAUDE_VALIDATION_REVISION_PROMPT
    )

    custom_prompt = "custom authoring policy"
    for provider in ("codex", "claude"):
        assert (
            select(
                provider=provider,
                build_prompt=custom_prompt,
                context={"validation_summary": {"status": "failed"}},
            )
            is custom_prompt
        )


def test_real_codex_target_selection_uses_anonymous_catalog_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    catalog = tmp_path / "catalog"
    package = catalog / "packages" / "7"
    package.mkdir(parents=True)
    (catalog / "catalog.json").write_text('{"packages":[7]}\n', encoding="utf-8")
    (package / "router.py").write_text("def route(ctx, url): return object()\n")

    session = tmp_path / "anonymous" / "session"
    workspace = session / "workspace"
    codex_home = session / "codex-home"
    workspace.mkdir(parents=True)
    codex_home.mkdir()
    captured: dict[str, object] = {}

    def turn(**kwargs: object) -> SimpleNamespace:
        captured.update(kwargs)
        model_cwd = Path(kwargs["cwd"])  # type: ignore[arg-type]
        assert model_cwd == workspace
        assert (model_cwd / "catalog.json").read_text(encoding="utf-8") == (
            '{"packages":[7]}\n'
        )
        assert (model_cwd / "packages" / "7" / "router.py").is_file()
        return SimpleNamespace(
            envelope=SimpleNamespace(
                action="finish",
                reason="reuse:7",
                payload_json="{}",
            ),
            metrics={"model_invoked": True},
        )

    monkeypatch.setattr(
        generation_provider, "resolve_agent_turn_for_run", lambda _provider: turn
    )
    monkeypatch.setattr(
        codex_home_module,
        "prepare_site_ai_codex_runtime",
        lambda: {
            "session_root": session,
            "workspace": workspace,
            "codex_home": codex_home,
        },
    )
    monkeypatch.setattr(
        codex_home_module, "cleanup_site_ai_codex_home", lambda _path: None
    )

    result = target_selection.run_agent_target_selection(
        workspace=catalog,
        prompt="choose",
    )

    assert result.choice == "reuse"
    assert result.package_id == 7
    assert captured["anonymous_cli_runtime"] is True
    assert captured["sandbox"] == "read-only"


def test_fresh_generation_api_requires_workflow_frozen_package_and_validator() -> None:
    parameters = inspect.signature(agent_generation.run_agent_generation).parameters
    for required in (
        "target_package_id",
        "operation",
        "workspace",
        "validate_candidate",
        "authoring_mcp_env",
        "authoring_tool_call_limit",
        "authoring_uncached_token_limit",
        "authoring_wall_time_limit_seconds",
        "authoring_handoff",
        "authoring_cgroup_root",
    ):
        assert parameters[required].default is inspect.Parameter.empty
    for legacy in ("register_script", "storage_factory", "script_root"):
        assert legacy not in parameters


@pytest.mark.parametrize(
    "package_id",
    [
        0,
        True,
        1.0,
        "bad",
        SIGNED_INT32_MIN - 1,
        SIGNED_INT32_MAX + 1,
    ],
)
def test_generation_rejects_default_or_invalid_package_ids(package_id) -> None:
    with pytest.raises(
        generation_errors.AgentGenerationError,
        match="nonzero PostgreSQL INTEGER",
    ):
        agent_generation.run_agent_generation(
            apex=SimpleNamespace(id=1, apex_hostname="example.test"),
            target_package_id=package_id,
            operation="create",
            workspace="unused",
            validate_candidate=lambda _path: {"status": "ok"},
            run_root="unused",
            run_id="unused",
            repo_root="unused",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_tool_call_limit=160,
            authoring_uncached_token_limit=1_000_000,
            authoring_wall_time_limit_seconds=None,
            authoring_handoff=object(),  # type: ignore[arg-type]
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
        )


@pytest.mark.parametrize(
    "package_id",
    [SIGNED_INT32_MIN, -1, 1, SIGNED_INT32_MAX],
)
def test_generation_accepts_every_nondefault_signed_package_id(
    package_id: int,
) -> None:
    assert generation_constraints.nondefault_package_id(package_id) == package_id


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (f"reuse:{SIGNED_INT32_MIN}", SIGNED_INT32_MIN),
        ("reuse:-1", -1),
        ("reuse:1", 1),
        (f"reuse:{SIGNED_INT32_MAX}", SIGNED_INT32_MAX),
    ],
)
def test_target_selection_accepts_canonical_signed_package_reason(
    tmp_path: Path,
    reason: str,
    expected: int,
) -> None:
    catalog = tmp_path / "catalog"
    catalog.mkdir()

    result = target_selection.run_agent_target_selection(
        workspace=catalog,
        prompt="choose",
        provider="codex",
        agent_turn=lambda **_kwargs: SimpleNamespace(
            envelope=SimpleNamespace(
                action="finish",
                reason=reason,
                payload_json="{}",
            ),
            metrics={},
        ),
    )

    assert result.choice == "reuse"
    assert result.package_id == expected


@pytest.mark.parametrize(
    "reason",
    [
        "reuse:0",
        "reuse:-0",
        "reuse:+1",
        "reuse:01",
        f"reuse:{SIGNED_INT32_MIN - 1}",
        f"reuse:{SIGNED_INT32_MAX + 1}",
    ],
)
def test_target_selection_rejects_noncanonical_or_out_of_range_package_reason(
    tmp_path: Path,
    reason: str,
) -> None:
    catalog = tmp_path / "catalog"
    catalog.mkdir()

    with pytest.raises(generation_errors.AgentGenerationError):
        target_selection.run_agent_target_selection(
            workspace=catalog,
            prompt="choose",
            provider="codex",
            agent_turn=lambda **_kwargs: SimpleNamespace(
                envelope=SimpleNamespace(
                    action="finish",
                    reason=reason,
                    payload_json="{}",
                ),
                metrics={},
            ),
        )


def test_generation_rejects_unknown_operation_before_starting_work() -> None:
    with pytest.raises(
        generation_errors.AgentGenerationError, match="unsupported package operation"
    ):
        agent_generation.run_agent_generation(
            apex=SimpleNamespace(id=1, apex_hostname="example.test"),
            target_package_id=7,
            operation="legacy",  # type: ignore[arg-type]
            workspace="unused",
            validate_candidate=lambda _path: {"status": "ok"},
            run_root="unused",
            run_id="unused",
            repo_root="unused",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_tool_call_limit=160,
            authoring_uncached_token_limit=1_000_000,
            authoring_wall_time_limit_seconds=None,
            authoring_handoff=object(),  # type: ignore[arg-type]
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
        )


@pytest.mark.parametrize(
    "tool_call_limit",
    (0, -1, True, "160", 257, 10**1000),
)
def test_generation_rejects_invalid_or_unprojectable_host_tool_call_limit(
    tool_call_limit: object,
) -> None:
    with pytest.raises(
        generation_errors.AgentGenerationError,
        match="authoring_tool_call_limit must be a positive integer",
    ):
        agent_generation.run_agent_generation(
            apex=SimpleNamespace(id=1, apex_hostname="example.test"),
            target_package_id=7,
            operation="create",
            workspace="unused",
            validate_candidate=lambda _path: {"status": "ok"},
            run_root="unused",
            run_id="unused",
            repo_root="unused",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_tool_call_limit=tool_call_limit,  # type: ignore[arg-type]
            authoring_uncached_token_limit=1_000_000,
            authoring_wall_time_limit_seconds=None,
            authoring_handoff=object(),  # type: ignore[arg-type]
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
        )


def test_generation_accepts_exact_authoring_audit_event_boundary() -> None:
    assert generation_constraints.positive_tool_call_limit(256) == 256


@pytest.mark.parametrize("uncached_token_limit", (0, -1, True, "1000000"))
def test_generation_rejects_non_positive_host_uncached_token_limit(
    uncached_token_limit: object,
) -> None:
    with pytest.raises(
        generation_errors.AgentGenerationError,
        match="authoring_uncached_token_limit must be a positive integer",
    ):
        agent_generation.run_agent_generation(
            apex=SimpleNamespace(id=1, apex_hostname="example.test"),
            target_package_id=7,
            operation="create",
            workspace="unused",
            validate_candidate=lambda _path: {"status": "ok"},
            run_root="unused",
            run_id="unused",
            repo_root="unused",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_tool_call_limit=160,
            authoring_uncached_token_limit=uncached_token_limit,  # type: ignore[arg-type]
            authoring_wall_time_limit_seconds=None,
            authoring_handoff=object(),  # type: ignore[arg-type]
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
        )


@pytest.mark.parametrize(
    "wall_time_limit",
    (True, 0, -1, "2399.5", float("nan"), float("inf"), float("-inf")),
)
def test_generation_rejects_invalid_host_wall_time_limit(
    wall_time_limit: object,
) -> None:
    with pytest.raises(
        generation_errors.AgentGenerationError,
        match="authoring_wall_time_limit_seconds must be finite and positive",
    ):
        agent_generation.run_agent_generation(
            apex=SimpleNamespace(id=1, apex_hostname="example.test"),
            target_package_id=7,
            operation="create",
            workspace="unused",
            validate_candidate=lambda _path: {"status": "ok"},
            run_root="unused",
            run_id="unused",
            repo_root="unused",
            authoring_mcp_env={
                BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                BROKER_TOKEN_ENV: "0" * 64,
            },
            authoring_tool_call_limit=160,
            authoring_uncached_token_limit=1_000_000,
            authoring_wall_time_limit_seconds=wall_time_limit,  # type: ignore[arg-type]
            authoring_handoff=object(),  # type: ignore[arg-type]
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
        )


def test_generation_has_no_fixed_validation_revision_setting() -> None:
    assert not hasattr(agent_generation, "_agent_max_validation_revisions")
    source = inspect.getsource(agent_generation)
    assert "max_validation_revisions" not in source
    assert "FinishArtifacts" not in source
    assert "register_generated_script" not in source
