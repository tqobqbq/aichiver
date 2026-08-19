from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import aichiver.site_ai.authoring.agents.codex.home as codex_home_module
from aichiver.site_ai.authoring.generation import conversation as generation_conversation
from aichiver.site_ai.authoring.generation import errors as generation_errors
from aichiver.site_ai.authoring.generation import flow as agent_generation
from aichiver.site_ai.authoring.generation import provider as generation_provider
from aichiver.site_ai.authoring.generation import reference as agent_reference
from aichiver.site_ai.authoring.agents.lease import ControlEnvelope
from aichiver.site_ai.authoring.agents.supervisor import AgentTurnResult
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.package.tree import PackageTree


_TEST_AUTHORING_CGROUP_ROOT = Path("/__aichiver_test_authoring_cgroup__")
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
        "def route(ctx, url):\n    return object()\n",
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

    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    monkeypatch.setattr(
        generation_provider,
        "resolve_agent_turn_for_run",
        lambda _provider, model_identity=None: turn,
    )
    monkeypatch.setattr(
        generation_provider,
        "codex_model_identity",
        lambda: ("gpt-5.6-luna", "max"),
    )
    monkeypatch.setattr(
        codex_home_module,
        "scrub_stale_site_ai_codex_homes",
        lambda path: prepared.append(Path(path)),
    )
    monkeypatch.setattr(
        codex_home_module,
        "prepare_site_ai_codex_runtime",
        lambda: {
            "session_root": model_workspace.parent,
            "workspace": model_workspace,
            "codex_home": codex_home,
        },
    )
    monkeypatch.setattr(
        codex_home_module,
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
    conversation = generation_conversation.AgentGenerationConversation(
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
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    conversation = generation_conversation.AgentGenerationConversation(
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
    monkeypatch.setattr(
        codex_home_module,
        "cleanup_site_ai_codex_home",
        cleanup_home,
    )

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
                generation_errors.AgentGenerationError,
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

    monkeypatch.setattr(generation_provider, "resolve_agent_turn", lambda _provider: turn)

    def unexpected_policy_read() -> tuple[str, str]:
        raise AssertionError("a supplied model identity must not be resolved twice")

    monkeypatch.setattr(
        generation_provider,
        "codex_model_identity",
        unexpected_policy_read,
    )
    resolved = generation_provider.resolve_agent_turn_for_run(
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
    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "codex")
    identities = iter((("gpt-5.6-luna", "max"), ("gpt-5.6-terra", "max")))
    bound_identities: list[tuple[str, str] | None] = []
    invoked: list[dict[str, object]] = []

    monkeypatch.setattr(
        generation_provider,
        "codex_model_identity",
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
        generation_provider,
        "resolve_agent_turn_for_run",
        resolve_turn,
    )
    monkeypatch.setattr(
        codex_home_module,
        "scrub_stale_site_ai_codex_homes",
        lambda _path: None,
    )
    monkeypatch.setattr(
        codex_home_module,
        "prepare_site_ai_codex_runtime",
        lambda: {
            "session_root": model_workspace.parent,
            "workspace": model_workspace,
            "codex_home": codex_home,
        },
    )
    monkeypatch.setattr(
        codex_home_module,
        "cleanup_site_ai_codex_home",
        lambda _path: None,
    )
    conversation = generation_conversation.AgentGenerationConversation(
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
        generation_errors.AgentGenerationError,
        match="model identity changed",
    ):
        conversation.begin_invocation()

    assert bound_identities == [("gpt-5.6-luna", "max")]
    assert invoked == []
    conversation.close()
