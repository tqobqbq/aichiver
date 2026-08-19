from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import aichiver.site_ai.authoring.agents.session_driver as agent_session_driver
import aichiver.site_ai.authoring.agents.supervisor as agent_supervisor
from aichiver.site_ai.authoring.generation import flow as agent_generation
from aichiver.site_ai.authoring.generation import reference as agent_reference
from aichiver.site_ai.authoring.review.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    CANDIDATE_VISIBILITY_ATTESTATION_PROFILE,
)
from aichiver.site_ai.authoring.visibility.credentials import (
    model_boundary_forbidden_values,
)
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)
from aichiver.site_ai.authoring.visibility.aggregate import (
    ModelVisibleLeakageError,
)
from aichiver.site_ai.authoring.mcp.runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from aichiver.site_ai.package.asset_lock import package_asset_lock
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.package.tree import PackageTree


_TEST_AUTHORING_CGROUP_ROOT = Path("/__aichiver_test_authoring_cgroup__")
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

    monkeypatch.setenv("AICHIVER_LLM_CLI_PROVIDER", "claude")
    monkeypatch.setattr(agent_supervisor, "SiteAiAgentSupervisor", FakeSupervisor)
    monkeypatch.setattr(agent_session_driver, "drive_autonomous_session", fake_drive)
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
                "AICHIVER_DATABASE_URL": database_url,
                "AICHIVER_PROXY_0": proxy_url,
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
    assert host_only["AICHIVER_DATABASE_URL"] == database_url  # type: ignore[index]
    assert host_only["AICHIVER_PROXY_0"] == proxy_url  # type: ignore[index]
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
    forbidden = model_boundary_forbidden_values({"AICHIVER_DATABASE_URL": secret})
    audit = audit_model_visible_value(
        secret,
        forbidden_values=forbidden,
    )
    error = ModelVisibleLeakageError("candidate", audit)
    assert audit["passed"] is False
    assert secret not in json.dumps(audit, sort_keys=True)
    assert secret not in str(error)
    assert "never-print-this" not in repr(error)
