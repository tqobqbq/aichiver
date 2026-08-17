from __future__ import annotations

import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from webarchiver.site_ai import agent_generation
from webarchiver.site_ai import agent_reference
from webarchiver.site_ai.agent_lease import ControlEnvelope
from webarchiver.site_ai.agent_supervisor import (
    AgentTurnResult,
    AutonomousSessionDeadlineExceeded,
)
from webarchiver.site_ai.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    CANDIDATE_VISIBILITY_ATTESTATION_PROFILE,
)
from webarchiver.site_ai.model_visibility import (
    ModelVisibleLeakageError,
    audit_model_visible_value,
    model_boundary_forbidden_values,
)
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.package_layout import PackageLayout
from webarchiver.site_ai.package_tree import PackageTree


_TEST_AUTHORING_CGROUP_ROOT = Path("/__webarchiver_test_authoring_cgroup__")


def test_provider_resolution_preserves_codex_and_claude(monkeypatch) -> None:
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_PROVIDER", raising=False)
    assert agent_generation.resolve_cli_provider_name() == "codex"
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", " CLAUDE ")
    assert agent_generation.resolve_cli_provider_name() == "claude"


def test_unknown_provider_fails_closed() -> None:
    with pytest.raises(agent_generation.AgentGenerationError, match="unsupported"):
        agent_generation.resolve_agent_turn("unknown")


def test_agent_generation_failure_accessor_rejects_unsealed_metrics_spoof() -> None:
    error = agent_generation.AgentGenerationError(
        "dynamic secret",
        metrics={
            "generation_failure": {
                "profile": "webarchiver-site-ai-generation-failure-v1",
                "phase": "provider_turn",
                "action": "transport_error",
            }
        },
    )
    assert agent_generation.agent_generation_failure_projection(error) is None


def test_default_authoring_prompt_routes_only_validation_feedback_to_compact_profile() -> (
    None
):
    select = agent_generation._effective_authoring_prompt

    assert (
        select(
            provider="codex",
            build_prompt=agent_generation.AUTONOMOUS_BUILD_PROMPT,
            context=None,
        )
        is agent_generation.AUTONOMOUS_BUILD_PROMPT
    )
    assert (
        select(
            provider="codex",
            build_prompt=agent_generation.AUTONOMOUS_BUILD_PROMPT,
            context={"review_instruction": "repair the reviewed candidate"},
        )
        is agent_generation.AUTONOMOUS_BUILD_PROMPT
    )
    assert (
        select(
            provider="codex",
            build_prompt=agent_generation.AUTONOMOUS_BUILD_PROMPT,
            context={"validation_summary": {}},
        )
        is agent_generation.VALIDATION_REVISION_PROMPT
    )
    assert (
        select(
            provider="codex",
            build_prompt=agent_generation.AUTONOMOUS_BUILD_PROMPT,
            context={
                "review_instruction": "preserve the human-requested behavior",
                "validation_summary": {"issues": []},
            },
        )
        is agent_generation.VALIDATION_REVISION_PROMPT
    )


def test_authoring_prompt_routing_preserves_claude_wire_and_custom_prompts() -> None:
    select = agent_generation._effective_authoring_prompt

    assert (
        select(
            provider="claude",
            build_prompt=agent_generation.AUTONOMOUS_BUILD_PROMPT,
            context={"review_instruction": "repair the reviewed candidate"},
        )
        is agent_generation.CLAUDE_AUTONOMOUS_BUILD_PROMPT
    )
    assert (
        select(
            provider="claude",
            build_prompt=agent_generation.AUTONOMOUS_BUILD_PROMPT,
            context={"validation_summary": {"status": "failed"}},
        )
        is agent_generation.CLAUDE_VALIDATION_REVISION_PROMPT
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
    (package / "router.py").write_text("def run(ctx, request): return None\n")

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
        agent_generation, "_resolve_agent_turn_for_run", lambda _provider: turn
    )
    monkeypatch.setattr(
        agent_generation,
        "prepare_site_ai_codex_runtime",
        lambda: {
            "session_root": session,
            "workspace": workspace,
            "codex_home": codex_home,
        },
    )
    monkeypatch.setattr(
        agent_generation, "cleanup_site_ai_codex_home", lambda _path: None
    )

    result = agent_generation.run_agent_target_selection(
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
        agent_generation.AgentGenerationError,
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
    assert agent_generation._nondefault_package_id(package_id) == package_id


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

    result = agent_generation.run_agent_target_selection(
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

    with pytest.raises(agent_generation.AgentGenerationError):
        agent_generation.run_agent_target_selection(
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
        agent_generation.AgentGenerationError, match="unsupported package operation"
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
        agent_generation.AgentGenerationError,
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
    assert agent_generation._positive_tool_call_limit(256) == 256


@pytest.mark.parametrize("uncached_token_limit", (0, -1, True, "1000000"))
def test_generation_rejects_non_positive_host_uncached_token_limit(
    uncached_token_limit: object,
) -> None:
    with pytest.raises(
        agent_generation.AgentGenerationError,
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
        agent_generation.AgentGenerationError,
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


def test_generation_conversation_reuses_runtime_and_session_across_outer_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    workspace = tmp_path / "candidate"
    reference = tmp_path / "reference"
    model_workspace = tmp_path / "anonymous" / "workspace"
    codex_home = tmp_path / "anonymous" / "codex-home"
    for path in (repo, workspace, reference, model_workspace, codex_home):
        path.mkdir(parents=True)
    (reference / "runtime.py").write_text("RUNTIME = True\n", encoding="utf-8")
    (workspace / "router.py").write_text(
        "def run(ctx, request):\n    return None\n",
        encoding="utf-8",
    )
    reference_sha256 = "b" * 64
    calls: list[dict[str, object]] = []
    agent_rows: list[dict[str, object]] = []
    prepared: list[Path] = []
    cleaned: list[Path] = []

    def turn(**kwargs: object) -> AgentTurnResult:
        calls.append(dict(kwargs))
        return AgentTurnResult(
            envelope=ControlEnvelope(
                action="finish",
                reason="done",
                payload_json="{}",
            ),
            session_id="thread-stable",
            metrics={"model_invoked": True},
        )

    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        agent_generation,
        "_resolve_agent_turn_for_run",
        lambda _provider, model_identity=None: turn,
    )
    monkeypatch.setattr(
        agent_generation,
        "_codex_model_identity",
        lambda: ("gpt-5.6-luna", "max"),
    )
    monkeypatch.setattr(
        agent_generation,
        "scrub_stale_site_ai_codex_homes",
        lambda path: prepared.append(Path(path)),
    )
    monkeypatch.setattr(
        agent_generation,
        "prepare_site_ai_codex_runtime",
        lambda: {
            "session_root": model_workspace.parent,
            "workspace": model_workspace,
            "codex_home": codex_home,
        },
    )
    monkeypatch.setattr(
        agent_generation,
        "cleanup_site_ai_codex_home",
        lambda path: cleaned.append(Path(path)),
    )
    monkeypatch.setattr(
        agent_reference,
        "validate_agent_reference_tree",
        lambda *_args, **_kwargs: {
            "status": "ok",
            "profile": "test-reference",
            "file_count": 1,
            "content_file_count": 1,
            "sha256": reference_sha256,
            "manifest_sha256": "c" * 64,
        },
    )

    default = repo / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=repo,
    )
    conversation = agent_generation.AgentGenerationConversation(
        workspace=workspace,
        target_package_id=7,
        run_root=tmp_path / "runs",
        run_id="stable-conversation",
        repo_root=repo,
        reference_root=reference,
        reference_sha256=reference_sha256,
        agent_turn=None,
    )

    def invoke(*, revision: bool, handoff: object, token: str) -> None:
        result = agent_generation.run_agent_generation(
            apex=SimpleNamespace(id=3, apex_hostname="example.test"),
            target_package_id=7,
            operation="create",
            workspace=workspace,
            validate_candidate=lambda path: {
                "status": "ok",
                "candidate_digest": PackageTree.capture(path).digest,
            },
            run_root=tmp_path / "runs",
            run_id="stable-conversation",
            repo_root=repo,
            authoring_mcp_env={
                BROKER_SOCKET_ENV: f"/tmp/site-ai-{token}.sock",
                BROKER_TOKEN_ENV: token * 64,
            },
            authoring_tool_call_limit=160,
            authoring_uncached_token_limit=1_000_000,
            authoring_wall_time_limit_seconds=5400,
            authoring_handoff=handoff,  # type: ignore[arg-type]
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            context=(
                {"validation_summary": {"issues": []}}
                if revision
                else {"entry_urls": ["https://example.test/"]}
            ),
            agent_reference_root=reference,
            agent_reference_sha256=reference_sha256,
            conversation=conversation,
        )
        assert result["status"] == "candidate_ready"
        agent_rows.append(result["agent"])  # type: ignore[arg-type]

    try:
        with package_asset_lock(layout, 7) as asset_lease:
            invoke(
                revision=False,
                handoff=asset_lease.authoring_handoff(),
                token="a",
            )
            invoke(
                revision=True,
                handoff=asset_lease.authoring_handoff(),
                token="d",
            )
        assert len(calls) == 2
        assert calls[0]["resume_session"] is None
        assert calls[1]["resume_session"] == "thread-stable"
        assert calls[0]["mcp_env"] != calls[1]["mcp_env"]
        assert calls[0]["authoring_handoff"] is not calls[1]["authoring_handoff"]
        assert [call["authoring_cgroup_root"] for call in calls] == [
            _TEST_AUTHORING_CGROUP_ROOT,
            _TEST_AUTHORING_CGROUP_ROOT,
        ]
        assert [row["turn_count"] for row in agent_rows] == [1, 1]
        assert [row["turns"][0]["turn"] for row in agent_rows] == [1, 2]  # type: ignore[index]
        assert prepared == [(tmp_path / "runs").resolve()]
        assert cleaned == []
    finally:
        conversation.close()

    assert cleaned == [codex_home]
    assert conversation.run.load_session("codex") is None


@pytest.mark.parametrize(
    ("fail_session", "fail_home"),
    ((False, False), (True, False), (False, True), (True, True)),
)
def test_generation_conversation_cleanup_attempts_both_resources_and_retries_failures(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_session: bool,
    fail_home: bool,
) -> None:
    repo = tmp_path / "repo"
    workspace = tmp_path / "candidate"
    reference = tmp_path / "reference"
    codex_home = tmp_path / "anonymous" / "codex-home"
    for path in (repo, workspace, reference, codex_home):
        path.mkdir(parents=True)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    conversation = agent_generation.AgentGenerationConversation(
        workspace=workspace,
        target_package_id=7,
        run_root=tmp_path / "runs",
        run_id="cleanup-conversation",
        repo_root=repo,
        reference_root=reference,
        reference_sha256=None,
        agent_turn=lambda **_kwargs: None,
    )
    conversation._isolated_home = codex_home
    failures = {"session": fail_session, "home": fail_home}
    calls: list[tuple[str, object]] = []

    def discard_session(provider: str) -> None:
        calls.append(("session", provider))
        if failures["session"]:
            raise OSError("session cleanup sentinel")

    def cleanup_home(path: Path) -> None:
        calls.append(("home", Path(path)))
        if failures["home"]:
            raise OSError("home cleanup sentinel")

    monkeypatch.setattr(conversation.run, "discard_session", discard_session)
    monkeypatch.setattr(agent_generation, "cleanup_site_ai_codex_home", cleanup_home)

    if fail_session or fail_home:
        with pytest.raises(Exception) as caught:
            conversation.close()
        if fail_session and fail_home:
            assert isinstance(caught.value, ExceptionGroup)
            assert caught.value.message == "generation conversation cleanup failed"
            assert len(caught.value.exceptions) == 2
            assert {str(error) for error in caught.value.exceptions} == {
                "generation conversation session cleanup failed",
                "generation conversation runtime cleanup failed",
            }
        else:
            assert isinstance(
                caught.value,
                agent_generation.AgentGenerationError,
            )
    else:
        conversation.close()

    assert calls == [("session", "codex"), ("home", codex_home)]
    failures.update(session=False, home=False)
    conversation.close()
    expected_after_retry = [("session", "codex"), ("home", codex_home)]
    if fail_session:
        expected_after_retry.append(("session", "codex"))
    if fail_home:
        expected_after_retry.append(("home", codex_home))
    assert calls == expected_after_retry
    conversation.close()
    assert calls == expected_after_retry


def test_resolved_codex_turn_uses_supplied_identity_without_rereading_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def turn(**kwargs: object) -> None:
        captured.update(kwargs)

    monkeypatch.setattr(agent_generation, "resolve_agent_turn", lambda _provider: turn)

    def unexpected_policy_read() -> tuple[str, str]:
        raise AssertionError("a supplied model identity must not be resolved twice")

    monkeypatch.setattr(
        agent_generation,
        "_codex_model_identity",
        unexpected_policy_read,
    )
    resolved = agent_generation._resolve_agent_turn_for_run(
        "codex",
        model_identity=("gpt-5.6-luna", "max"),
    )
    resolved(prompt="sentinel")

    assert captured == {
        "model": "gpt-5.6-luna",
        "reasoning_effort": "max",
        "prompt": "sentinel",
    }


def test_generation_conversation_fails_before_first_turn_when_model_identity_drifts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    workspace = tmp_path / "candidate"
    reference = tmp_path / "reference"
    model_workspace = tmp_path / "anonymous" / "workspace"
    codex_home = tmp_path / "anonymous" / "codex-home"
    for path in (repo, workspace, reference, model_workspace, codex_home):
        path.mkdir(parents=True)
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "codex")
    identities = iter((("gpt-5.6-luna", "max"), ("gpt-5.6-terra", "max")))
    bound_identities: list[tuple[str, str] | None] = []
    invoked: list[dict[str, object]] = []

    monkeypatch.setattr(
        agent_generation,
        "_codex_model_identity",
        lambda: next(identities),
    )

    def resolve_turn(
        _provider: str,
        model_identity: tuple[str, str] | None = None,
    ):
        bound_identities.append(model_identity)

        def turn(**kwargs: object) -> None:
            invoked.append(dict(kwargs))

        return turn

    monkeypatch.setattr(
        agent_generation,
        "_resolve_agent_turn_for_run",
        resolve_turn,
    )
    monkeypatch.setattr(
        agent_generation,
        "scrub_stale_site_ai_codex_homes",
        lambda _path: None,
    )
    monkeypatch.setattr(
        agent_generation,
        "prepare_site_ai_codex_runtime",
        lambda: {
            "session_root": model_workspace.parent,
            "workspace": model_workspace,
            "codex_home": codex_home,
        },
    )
    monkeypatch.setattr(
        agent_generation,
        "cleanup_site_ai_codex_home",
        lambda _path: None,
    )
    conversation = agent_generation.AgentGenerationConversation(
        workspace=workspace,
        target_package_id=7,
        run_root=tmp_path / "runs",
        run_id="drift-conversation",
        repo_root=repo,
        reference_root=reference,
        reference_sha256=None,
        agent_turn=None,
    )

    with pytest.raises(
        agent_generation.AgentGenerationError,
        match="model identity changed",
    ):
        conversation.begin_invocation()

    assert bound_identities == [("gpt-5.6-luna", "max")]
    assert invoked == []
    conversation.close()


def test_forbidden_boundary_values_are_audit_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    workspace = tmp_path / "candidate"
    repo.mkdir()
    workspace.mkdir()
    (workspace / "router.py").write_text(
        "def route(request, ctx):\n"
        "    token = request\n"
        "    return {} if token is not None else {}\n"
    )
    (workspace / "lifecycle.py").write_text(
        "def prepare(ctx): pass\n" "def trial(ctx): pass\n" "def cleanup(ctx): pass\n"
    )
    database_url = "postgresql://audit_user:never-expose-this@example.invalid/db"
    broker_socket = "/tmp/never-expose-authoring.sock"
    broker_token = "a" * 64
    proxy_url = "http://proxy_user:never-expose-that@proxy.invalid:8080"
    captured: dict[str, object] = {}
    reference_validations: list[str | None] = []
    reference_sha256 = "b" * 64

    class FakeSupervisor:
        def __init__(self, **kwargs: object) -> None:
            captured["supervisor"] = kwargs
            self.run = kwargs["run"]
            self.turn_metrics: list[dict[str, object]] = []

    def fake_drive(
        supervisor: FakeSupervisor,
        **kwargs: object,
    ) -> SimpleNamespace:
        captured["drive"] = kwargs
        lease = SimpleNamespace(
            draft_root=workspace,
            target_package_id=7,
        )
        report = kwargs["validate_finish"](lease, SimpleNamespace())  # type: ignore[operator]
        return SimpleNamespace(
            lease=lease,
            envelope=SimpleNamespace(action="finish", reason="done"),
            validation_report=report,
        )

    def build_reference(
        _repo: Path,
        reference: Path,
        **_kwargs: object,
    ) -> None:
        reference.mkdir(parents=True)

    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr(agent_generation, "SiteAiAgentSupervisor", FakeSupervisor)
    monkeypatch.setattr(agent_generation, "drive_autonomous_session", fake_drive)
    monkeypatch.setattr(agent_reference, "build_agent_reference_tree", build_reference)

    def validate_reference(
        *_args: object,
        expected_sha256: str | None = None,
        **_kwargs: object,
    ) -> dict[str, object]:
        reference_validations.append(expected_sha256)
        if expected_sha256 is not None:
            assert expected_sha256 == reference_sha256
        return {
            "status": "ok",
            "profile": "test-reference",
            "file_count": 1,
            "content_file_count": 1,
            "sha256": reference_sha256,
            "manifest_sha256": "c" * 64,
        }

    monkeypatch.setattr(
        agent_reference,
        "validate_agent_reference_tree",
        validate_reference,
    )

    default = repo / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=repo,
    )
    with package_asset_lock(layout, 7) as asset_lease:
        authoring_handoff = asset_lease.authoring_handoff()
        result = agent_generation.run_agent_generation(
            apex=SimpleNamespace(id=3, apex_hostname="example.test"),
            target_package_id=7,
            operation="create",
            workspace=workspace,
            validate_candidate=lambda path: {
                "status": "ok",
                "candidate_digest": PackageTree.capture(path).digest,
            },
            run_root=tmp_path / "runs",
            run_id="safe-run",
            repo_root=repo,
            authoring_mcp_env={
                BROKER_SOCKET_ENV: broker_socket,
                BROKER_TOKEN_ENV: broker_token,
            },
            authoring_tool_call_limit=160,
            authoring_uncached_token_limit=123_456,
            authoring_wall_time_limit_seconds=2399.5,
            authoring_handoff=authoring_handoff,
            authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
            context={
                "entry_urls": ["https://example.test/"],
                "tool_call_limit": 999_999,
                "uncached_token_limit": 999_999,
                "wall_time_limit_seconds": 1.0,
            },
            forbidden_boundary_values={
                "WEBARCHIVER_DATABASE_URL": database_url,
                "WEBARCHIVER_PROXY_0": proxy_url,
            },
            agent_turn=lambda **_kwargs: None,
        )

    assert captured["supervisor"]["authoring_mcp_env"] == {  # type: ignore[index]
        BROKER_SOCKET_ENV: broker_socket,
        BROKER_TOKEN_ENV: broker_token,
    }
    assert captured["supervisor"]["authoring_handoff"] is authoring_handoff  # type: ignore[index]
    assert captured["supervisor"]["authoring_cgroup_root"] == (  # type: ignore[index]
        _TEST_AUTHORING_CGROUP_ROOT
    )
    assert captured["supervisor"]["mcp_runtime_sha256"] == reference_sha256  # type: ignore[index]
    host_only = captured["supervisor"]["host_only_forbidden_values"]  # type: ignore[index]
    assert host_only["WEBARCHIVER_DATABASE_URL"] == database_url  # type: ignore[index]
    assert host_only["WEBARCHIVER_PROXY_0"] == proxy_url  # type: ignore[index]
    assert captured["drive"]["context"]["tool_call_limit"] == 160  # type: ignore[index]
    assert captured["drive"]["context"]["uncached_token_limit"] == 123_456  # type: ignore[index]
    assert captured["drive"]["context"]["wall_time_limit_seconds"] == 2399.5  # type: ignore[index]
    assert captured["drive"]["session_timeout_seconds"] == 2399.5  # type: ignore[index]
    assert '"tool_call_limit"' not in captured["drive"]["prompt"]  # type: ignore[operator,index]
    assert '"uncached_token_limit"' not in captured["drive"]["prompt"]  # type: ignore[operator,index]
    assert '"wall_time_limit_seconds":2399.5' in captured["drive"]["prompt"]  # type: ignore[operator,index]
    assert reference_validations == [None, reference_sha256]
    assert result["reference_snapshot"] == {
        "status": "ok",
        "profile": "test-reference",
        "file_count": 1,
        "content_file_count": 1,
        "sha256": reference_sha256,
        "manifest_sha256": "c" * 64,
    }
    validation = result["validation"]
    assert isinstance(validation, dict)
    attestation = validation[CANDIDATE_VISIBILITY_ATTESTATION_KEY]
    assert isinstance(attestation, dict)
    assert attestation["profile"] == CANDIDATE_VISIBILITY_ATTESTATION_PROFILE
    assert attestation["candidate_digest"] == PackageTree.capture(workspace).digest
    audit = attestation["audit"]
    assert isinstance(audit, dict)
    assert audit["passed"] is True
    assert audit["checked_sources"] == 2
    model_input = json.dumps(captured["drive"], default=str, sort_keys=True)
    result_text = json.dumps(result, default=str, sort_keys=True)
    assert "run_root" not in result["agent"]
    persisted = "\n".join(
        path.read_text(errors="replace")
        for path in (tmp_path / "runs").rglob("*")
        if path.is_file()
    )
    for secret in (
        database_url,
        "never-expose-this",
        broker_socket,
        broker_token,
        proxy_url,
        "never-expose-that",
    ):
        assert secret not in model_input
        assert secret not in result_text
        assert secret not in persisted


def test_forbidden_boundary_leak_error_is_value_free() -> None:
    secret = "postgresql://audit_user:never-print-this@example.invalid/db"
    forbidden = model_boundary_forbidden_values({"WEBARCHIVER_DATABASE_URL": secret})
    audit = audit_model_visible_value(
        secret,
        forbidden_values=forbidden,
    )
    error = ModelVisibleLeakageError("candidate", audit)
    assert audit["passed"] is False
    assert secret not in json.dumps(audit, sort_keys=True)
    assert secret not in str(error)
    assert "never-print-this" not in repr(error)


def test_deadline_failure_preserves_recorded_supervisor_turn_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    workspace = tmp_path / "candidate"
    repo.mkdir()
    workspace.mkdir()
    reference_sha256 = "d" * 64
    provider_turn = {
        "model_invoked": True,
        "elapsed_seconds": 12.5,
        "tool_call_count": 3,
        "tool_name_counts": {"provider-tool-sentinel": 3},
        "usage": {
            "input_tokens": 100,
            "cached_input_tokens": 80,
            "output_tokens": 10,
            "total_tokens": 110,
        },
        "stream_budget": {
            "profile": "webarchiver-codex-stream-budget-v2",
            "configured": True,
            "observer_attached": True,
        },
    }

    class FakeSupervisor:
        def __init__(self, **kwargs: object) -> None:
            self.run = kwargs["run"]
            self.turn_metrics = [provider_turn]
            self.autonomous_session_budget = {
                "profile": "webarchiver-autonomous-session-budget-v2",
                "deadline_exceeded": True,
                "stop_reason": "deadline_exceeded",
                "stage": "finish",
                "timeout_seconds": 12.5,
            }

    def fail_at_deadline(*_args: object, **_kwargs: object) -> None:
        raise AutonomousSessionDeadlineExceeded(
            {
                "profile": "webarchiver-autonomous-session-budget-v2",
                "timeout_seconds": 12.5,
                "stage": "build_initial",
            }
        )

    def build_reference(
        _repo: Path,
        reference: Path,
        **_kwargs: object,
    ) -> None:
        reference.mkdir(parents=True)

    def validate_reference(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "status": "ok",
            "profile": "test-reference",
            "file_count": 1,
            "content_file_count": 1,
            "sha256": reference_sha256,
            "manifest_sha256": "e" * 64,
        }

    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr(agent_generation, "SiteAiAgentSupervisor", FakeSupervisor)
    monkeypatch.setattr(agent_generation, "drive_autonomous_session", fail_at_deadline)
    monkeypatch.setattr(agent_reference, "build_agent_reference_tree", build_reference)
    monkeypatch.setattr(
        agent_reference,
        "validate_agent_reference_tree",
        validate_reference,
    )

    default = repo / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=repo,
    )
    with package_asset_lock(layout, 7) as asset_lease:
        with pytest.raises(agent_generation.AgentGenerationError) as raised:
            agent_generation.run_agent_generation(
                apex=SimpleNamespace(id=3, apex_hostname="example.test"),
                target_package_id=7,
                operation="create",
                workspace=workspace,
                validate_candidate=lambda path: {
                    "status": "ok",
                    "candidate_digest": PackageTree.capture(path).digest,
                },
                run_root=tmp_path / "runs",
                run_id="deadline-run",
                repo_root=repo,
                authoring_mcp_env={
                    BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                    BROKER_TOKEN_ENV: "0" * 64,
                },
                authoring_tool_call_limit=160,
                authoring_uncached_token_limit=1_000_000,
                authoring_wall_time_limit_seconds=None,
                authoring_handoff=asset_lease.authoring_handoff(),
                authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
                agent_turn=lambda **_kwargs: None,
            )

    metrics = raised.value.metrics
    assert metrics is not None
    assert metrics["run_id"] == "deadline-run"
    assert metrics["elapsed_seconds"] == 12.5
    assert metrics["tool_call_count"] == 3
    assert metrics["tool_name_counts"] == {"provider-tool-sentinel": 3}
    assert metrics["usage"] == {
        "cached_input_tokens": 80,
        "input_tokens": 100,
        "output_tokens": 10,
        "total_tokens": 110,
    }
    assert metrics["timed_out"] is True
    assert metrics["inconclusive"] is True
    assert metrics["deadline_exceeded"] is True
    assert metrics["stage"] == "finish"
    assert metrics["timeout_seconds"] == 12.5
    assert metrics["turns"] == [provider_turn]


def test_provider_failure_exposes_usage_from_all_recorded_turn_deltas(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    workspace = tmp_path / "candidate"
    repo.mkdir()
    workspace.mkdir()
    reference_sha256 = "d" * 64
    first_turn = {
        "model_invoked": True,
        "usage_accounting_complete": True,
        "usage": {
            "input_tokens": 100,
            "cached_input_tokens": 80,
            "output_tokens": 10,
            "total_tokens": 110,
        },
    }
    second_turn = {
        "model_invoked": True,
        "usage_accounting_complete": True,
        "inconclusive": True,
        "provider_stall": True,
        "usage": {
            "input_tokens": 20,
            "cached_input_tokens": 10,
            "output_tokens": 5,
            "total_tokens": 25,
        },
    }

    class FakeSupervisor:
        def __init__(self, **kwargs: object) -> None:
            self.run = kwargs["run"]
            self.turn_metrics = [first_turn, second_turn]

    class ProviderFailure(RuntimeError):
        def __init__(self) -> None:
            self.metrics = second_turn
            super().__init__("provider failed")

    def fail_after_two_turns(*_args: object, **_kwargs: object) -> None:
        raise ProviderFailure

    def build_reference(
        _repo: Path,
        reference: Path,
        **_kwargs: object,
    ) -> None:
        reference.mkdir(parents=True)

    def validate_reference(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {
            "status": "ok",
            "profile": "test-reference",
            "file_count": 1,
            "content_file_count": 1,
            "sha256": reference_sha256,
            "manifest_sha256": "e" * 64,
        }

    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr(agent_generation, "SiteAiAgentSupervisor", FakeSupervisor)
    monkeypatch.setattr(
        agent_generation,
        "drive_autonomous_session",
        fail_after_two_turns,
    )
    monkeypatch.setattr(agent_reference, "build_agent_reference_tree", build_reference)
    monkeypatch.setattr(
        agent_reference,
        "validate_agent_reference_tree",
        validate_reference,
    )

    default = repo / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=repo,
    )
    with package_asset_lock(layout, 7) as asset_lease:
        with pytest.raises(agent_generation.AgentGenerationError) as raised:
            agent_generation.run_agent_generation(
                apex=SimpleNamespace(id=3, apex_hostname="example.test"),
                target_package_id=7,
                operation="create",
                workspace=workspace,
                validate_candidate=lambda _path: {"status": "ok"},
                run_root=tmp_path / "runs",
                run_id="two-turn-failure",
                repo_root=repo,
                authoring_mcp_env={
                    BROKER_SOCKET_ENV: "/tmp/site-ai-broker.sock",
                    BROKER_TOKEN_ENV: "0" * 64,
                },
                authoring_tool_call_limit=160,
                authoring_uncached_token_limit=1_000_000,
                authoring_wall_time_limit_seconds=None,
                authoring_handoff=asset_lease.authoring_handoff(),
                authoring_cgroup_root=_TEST_AUTHORING_CGROUP_ROOT,
                agent_turn=lambda **_kwargs: None,
            )

    assert isinstance(raised.value.__cause__, ProviderFailure)
    assert raised.value.metrics is not None
    assert raised.value.metrics["turn_count"] == 2
    assert raised.value.metrics["provider_stall"] is True
    assert raised.value.metrics["inconclusive"] is True
    assert raised.value.metrics["usage"] == {
        "cached_input_tokens": 90,
        "input_tokens": 120,
        "output_tokens": 15,
        "total_tokens": 135,
    }
