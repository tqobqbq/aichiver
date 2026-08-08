from __future__ import annotations

import inspect
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.site_ai import agent_generation
from webarchiver.site_ai import agent_reference
from webarchiver.site_ai.model_visibility import (
    ModelVisibleLeakageError,
    audit_model_visible_value,
    model_boundary_forbidden_values,
)
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.package_layout import PackageLayout


def test_provider_resolution_preserves_codex_and_claude(monkeypatch) -> None:
    monkeypatch.delenv("WEBARCHIVER_LLM_CLI_PROVIDER", raising=False)
    assert agent_generation.resolve_cli_provider_name() == "codex"
    monkeypatch.setenv("WEBARCHIVER_LLM_CLI_PROVIDER", " CLAUDE ")
    assert agent_generation.resolve_cli_provider_name() == "claude"


def test_unknown_provider_fails_closed() -> None:
    with pytest.raises(agent_generation.AgentGenerationError, match="unsupported"):
        agent_generation.resolve_agent_turn("unknown")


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

    monkeypatch.setattr(agent_generation, "_resolve_agent_turn_for_run", lambda _provider: turn)
    monkeypatch.setattr(
        agent_generation,
        "prepare_site_ai_codex_runtime",
        lambda: {
            "session_root": session,
            "workspace": workspace,
            "codex_home": codex_home,
        },
    )
    monkeypatch.setattr(agent_generation, "cleanup_site_ai_codex_home", lambda _path: None)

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
        "authoring_handoff",
    ):
        assert parameters[required].default is inspect.Parameter.empty
    for legacy in ("register_script", "storage_factory", "script_root"):
        assert legacy not in parameters


@pytest.mark.parametrize("package_id", [0, -1, True, "bad"])
def test_generation_rejects_default_or_invalid_package_ids(package_id) -> None:
    with pytest.raises(agent_generation.AgentGenerationError, match="positive integer"):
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
            authoring_handoff=object(),  # type: ignore[arg-type]
        )


def test_generation_rejects_unknown_operation_before_starting_work() -> None:
    with pytest.raises(agent_generation.AgentGenerationError, match="unsupported package operation"):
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
            authoring_handoff=object(),  # type: ignore[arg-type]
        )


def test_generation_has_no_fixed_validation_revision_setting() -> None:
    assert not hasattr(agent_generation, "_agent_max_validation_revisions")
    source = inspect.getsource(agent_generation)
    assert "max_validation_revisions" not in source
    assert "FinishArtifacts" not in source
    assert "register_generated_script" not in source


def test_forbidden_boundary_values_are_audit_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = tmp_path / "repo"
    workspace = tmp_path / "candidate"
    repo.mkdir()
    workspace.mkdir()
    (workspace / "router.py").write_text("def route(request, ctx): return {}\n")
    (workspace / "lifecycle.py").write_text(
        "def prepare(ctx): pass\n"
        "def trial(ctx): pass\n"
        "def cleanup(ctx): pass\n"
    )
    database_url = "postgresql://audit_user:never-expose-this@example.invalid/db"
    broker_socket = "/tmp/never-expose-authoring.sock"
    broker_token = "a" * 64
    proxy_url = "http://proxy_user:never-expose-that@proxy.invalid:8080"
    captured: dict[str, object] = {}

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
    monkeypatch.setattr(
        agent_reference,
        "validate_agent_reference_tree",
        lambda *_args, **_kwargs: None,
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
            validate_candidate=lambda _path: {"status": "ok"},
            run_root=tmp_path / "runs",
            run_id="safe-run",
            repo_root=repo,
            authoring_mcp_env={
                BROKER_SOCKET_ENV: broker_socket,
                BROKER_TOKEN_ENV: broker_token,
            },
            authoring_handoff=authoring_handoff,
            context={"entry_urls": ["https://example.test/"]},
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
    model_input = json.dumps(captured["drive"], default=str, sort_keys=True)
    result_text = json.dumps(result, default=str, sort_keys=True)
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
    forbidden = model_boundary_forbidden_values(
        {"WEBARCHIVER_DATABASE_URL": secret}
    )
    audit = audit_model_visible_value(
        secret,
        forbidden_values=forbidden,
    )
    error = ModelVisibleLeakageError("candidate", audit)
    assert audit["passed"] is False
    assert secret not in json.dumps(audit, sort_keys=True)
    assert secret not in str(error)
    assert "never-print-this" not in repr(error)
