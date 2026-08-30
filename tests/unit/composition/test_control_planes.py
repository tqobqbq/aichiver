from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import aichiver.composition.authoring as authoring_composition
from aichiver.composition.authoring import (
    AuthoringConfig,
    compose_authoring_runtime,
)
from aichiver.composition.governance import (
    GovernanceConfig,
    PackageGenerationUnavailable,
    UnavailablePackageGenerator,
    _activation_failure_policy,
    _validation_failure_policy,
    compose_governance_runtime,
)
from aichiver.composition.learning import DisabledLearningRuntime
from aichiver.composition.package_inputs import (
    build_package_inputs,
    compose_package_storage_inputs,
)
from aichiver.site_ai.authoring.generation.target_catalog import TargetCatalogLimits
from aichiver.site_ai.authoring.generation.capabilities import (
    DirectAuthoringCapabilities,
)
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.recovery import (
    activation_backend_terminated,
    validation_backend_terminated,
)
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.runtime.worker import WorkerCrashed, WorkerExecutionError


class _Session:
    def __init__(self) -> None:
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


class _Worker:
    def execute(self, envelope: object) -> object:
        raise AssertionError(f"unexpected worker execution: {envelope!r}")


class _Generator:
    def __init__(self) -> None:
        self.closed = 0

    def select_target(self, job: object) -> object:
        raise AssertionError(f"unexpected target selection: {job!r}")

    def generate(self, request: object) -> object:
        raise AssertionError(f"unexpected generation: {request!r}")

    def close(self) -> None:
        self.closed += 1


def _inputs(tmp_path: Path):
    project = tmp_path / "project"
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=project / "scripts/site_packages/0",
        project_root=project,
    )
    repository = PackageRepository(layout)
    exports = CommitExportStore(layout, repository)
    sessions: list[_Session] = []

    def session_factory():
        session = _Session()
        sessions.append(session)
        return session

    storage = compose_package_storage_inputs(
        session_factory=session_factory,  # type: ignore[arg-type]
        layout=layout,
        repository=repository,
        exports=exports,
    )
    return build_package_inputs(storage=storage), sessions


def _authoring_capabilities(tmp_path: Path) -> DirectAuthoringCapabilities:
    source = tmp_path / "authoring-source"
    approved = tmp_path / "authoring-approved"
    packfiles = tmp_path / "authoring-packfiles"
    for path in (source, approved, packfiles):
        path.mkdir(exist_ok=True)
    return DirectAuthoringCapabilities(
        application_dsn="postgresql://author@database.invalid/aichiver",
        artifact_packfile_root=packfiles,
        approved_knowledge_root=approved,
        source_read_paths=(source,),
    )


def test_package_inputs_hold_one_explicit_store_and_session_graph(
    tmp_path: Path,
) -> None:
    inputs, sessions = _inputs(tmp_path)

    assert inputs.repository.layout is inputs.layout
    assert inputs.exports.repository is inputs.repository
    assert inputs.workspaces.layout is inputs.layout
    assert inputs.knowledge_proposals.root == inputs.layout.knowledge_proposals
    with inputs.session_scope() as session:
        assert session is sessions[-1]
    assert sessions[-1].closed == 1


def test_governance_uses_injected_generator_worker_and_shared_stores(
    tmp_path: Path,
) -> None:
    inputs, _sessions = _inputs(tmp_path)
    generator = _Generator()
    worker = _Worker()
    runtime = compose_governance_runtime(
        inputs=inputs,
        operation_worker=worker,
        generator=generator,
        config=GovernanceConfig(
            owner="governance-test",
            claim_ttl=timedelta(minutes=5),
            reconcile_interval_seconds=1,
            authoring_cgroup_root=tmp_path / "cgroup",
            authoring_cleanup_seconds=1,
            application_deployment_revision="test-deployment",
        ),
    )

    assert runtime.workflow.generator is generator
    assert runtime.workflow.validation.operation_executor is worker
    assert (
        runtime.workflow.validation.backend_probe
        is validation_backend_terminated
    )
    assert runtime.workflow.activation.operation_executor is worker
    assert (
        runtime.workflow.activation.backend_probe
        is activation_backend_terminated
    )
    assert runtime.workflow.repository is inputs.repository
    assert runtime.workflow.exports is inputs.exports
    assert runtime.workflow.workspaces is inputs.workspaces
    assert runtime.workflow.knowledge_proposals is inputs.knowledge_proposals
    assert runtime.console.repository is inputs.repository
    assert runtime.console.exports is inputs.exports
    assert runtime.console.knowledge_proposals is inputs.knowledge_proposals
    assert runtime.delete_coordinator.assets.repository is inputs.repository
    assert runtime.delete_coordinator.assets.exports is inputs.exports
    assert runtime.delete_coordinator.assets.workspaces is inputs.workspaces
    assert (
        runtime.delete_coordinator.assets.knowledge_proposals
        is inputs.knowledge_proposals
    )
    assert runtime.console._command_provider() is runtime.workflow
    assert runtime.reconciler.runner is runtime.workflow
    assert runtime.status_snapshot().ready is True

    runtime.reconciler.last_error = ConnectionError("governance unavailable")
    status = runtime.status_snapshot()
    assert status.available is True
    assert status.ready is False
    assert status.degraded is True
    assert status.error_kind == "ConnectionError"

    runtime.close()
    runtime.close()
    assert runtime.status_snapshot().state == "stopped"


def test_governance_defaults_to_an_explicit_unavailable_generator(
    tmp_path: Path,
) -> None:
    inputs, _sessions = _inputs(tmp_path)
    runtime = compose_governance_runtime(
        inputs=inputs,
        operation_worker=_Worker(),
        config=GovernanceConfig(
            owner="governance-test",
            claim_ttl=timedelta(minutes=5),
            reconcile_interval_seconds=1,
            authoring_cgroup_root=None,
            authoring_cleanup_seconds=1,
            application_deployment_revision="test-deployment",
        ),
    )

    assert isinstance(runtime.workflow.generator, UnavailablePackageGenerator)
    with pytest.raises(PackageGenerationUnavailable, match="unavailable"):
        runtime.workflow.generator.select_target(object())  # type: ignore[arg-type]
    with pytest.raises(PackageGenerationUnavailable, match="unavailable"):
        runtime.workflow.generator.generate(object())  # type: ignore[arg-type]


def test_governance_starts_and_stops_its_reconciler_once(tmp_path: Path) -> None:
    inputs, _sessions = _inputs(tmp_path)
    runtime = compose_governance_runtime(
        inputs=inputs,
        operation_worker=_Worker(),
        config=GovernanceConfig(
            owner="governance-test",
            claim_ttl=timedelta(minutes=5),
            reconcile_interval_seconds=1,
            authoring_cgroup_root=None,
            authoring_cleanup_seconds=1,
            application_deployment_revision="test-deployment",
        ),
    )
    events: list[str] = []
    report = SimpleNamespace(failures=(), maintenance_error=None)
    runtime.reconciler.reconcile_once = lambda: events.append("reconcile") or report
    runtime.reconciler.start = lambda: events.append("start")

    async def stop() -> None:
        events.append("stop")

    runtime.reconciler.stop = stop

    async def scenario() -> None:
        await runtime.start()
        await runtime.start()
        assert runtime.reconciler.last_report is report
        await runtime.stop()
        await runtime.stop()

    asyncio.run(scenario())

    assert events == ["reconcile", "start", "stop"]
    assert runtime.status_snapshot().state == "stopped"


def test_authoring_constructs_only_the_injected_generator_from_shared_inputs(
    tmp_path: Path,
) -> None:
    inputs, _sessions = _inputs(tmp_path)
    generator = _Generator()
    captured: dict[str, object] = {}

    def generator_factory(**kwargs: object) -> _Generator:
        captured.update(kwargs)
        return generator

    config = AuthoringConfig(
        selection_root=tmp_path / "selection",
        run_root=tmp_path / "runs",
        authoring_cgroup_root=tmp_path / "cgroup",
        repo_root=tmp_path / "repository",
        catalog_limits=TargetCatalogLimits(),
        capabilities=_authoring_capabilities(tmp_path),
    )
    runtime = compose_authoring_runtime(
        inputs=inputs,
        config=config,
        preflight_receipt={
            "profile": "aichiver-site-ai-agent-preflight-v1",
            "status": "ready",
            "checks": {},
            "reasons": ["site-ai agent generation preflight is ready"],
        },
        generator_factory=generator_factory,
    )

    assert runtime.generator is generator
    assert captured["session_scope"] is inputs.session_scope
    assert captured["exports"] is inputs.exports
    assert captured["direct_capabilities"] is config.capabilities
    assert captured["selection_root"] == config.selection_root
    assert captured["run_root"] == config.run_root
    assert captured["authoring_cgroup_root"] == config.authoring_cgroup_root
    assert runtime.status_snapshot().ready is True
    assert runtime.preflight_snapshot()["status"] == "ready"

    runtime.close()
    runtime.close()
    assert generator.closed == 1
    assert runtime.status_snapshot().state == "stopped"


def test_authoring_status_and_receipt_follow_failed_preflight(
    tmp_path: Path,
) -> None:
    inputs, _sessions = _inputs(tmp_path)
    generator = _Generator()
    receipt = {
        "profile": "aichiver-site-ai-agent-preflight-v1",
        "status": "not_ready",
        "reasons": ["CLI agent provider is unavailable"],
        "provider": {"status": "not_ready", "provider_name": "codex"},
    }
    generator_calls = 0

    def generator_factory(**_kwargs: object) -> _Generator:
        nonlocal generator_calls
        generator_calls += 1
        return generator

    runtime = compose_authoring_runtime(
        inputs=inputs,
        config=AuthoringConfig(
            selection_root=tmp_path / "selection",
            run_root=tmp_path / "runs",
            authoring_cgroup_root=tmp_path / "cgroup",
            repo_root=tmp_path / "repository",
            catalog_limits=TargetCatalogLimits(),
            capabilities=_authoring_capabilities(tmp_path),
        ),
        generator_factory=generator_factory,
        preflight_receipt=receipt,
    )

    status = runtime.status_snapshot()
    assert status.state == "unavailable"
    assert status.available is False
    assert status.ready is False
    assert runtime.generator is None
    assert generator_calls == 0

    receipt["status"] = "ready"
    snapshot = runtime.preflight_snapshot()
    provider = snapshot["provider"]
    assert isinstance(provider, dict)
    provider["status"] = "ready"
    assert runtime.preflight_snapshot() == {
        "profile": "aichiver-site-ai-agent-preflight-v1",
        "status": "not_ready",
        "reasons": ["CLI agent provider is unavailable"],
        "provider": {"status": "not_ready", "provider_name": "codex"},
    }

    runtime.close()
    assert generator.closed == 0
    assert runtime.status_snapshot().state == "stopped"


def test_default_authoring_build_records_the_real_preflight_receipt(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    inputs, _sessions = _inputs(tmp_path)
    receipt = {
        "profile": "aichiver-site-ai-direct-preflight-v1",
        "status": "not_ready",
        "reasons": ["Codex unavailable"],
    }
    capabilities = _authoring_capabilities(tmp_path)
    settings = SimpleNamespace(
        database_url="postgresql+psycopg://aichiver@localhost/archive",
        local_artifact_root=str(tmp_path / "artifacts"),
        site_ai_authoring_run_root=str(tmp_path / "runs"),
        site_ai_authoring_cgroup_root=str(tmp_path / "cgroup"),
        site_ai_target_catalog_max_packages=10,
        site_ai_target_catalog_max_files=20,
        site_ai_target_catalog_max_source_bytes=30,
        site_ai_target_catalog_max_index_bytes=40,
    )
    preflight_call: dict[str, object] = {}
    composition_call: dict[str, object] = {}
    built_runtime = object()

    def build_preflight(
        direct_capabilities: DirectAuthoringCapabilities,
        **kwargs: object,
    ) -> dict[str, object]:
        preflight_call["capabilities"] = direct_capabilities
        preflight_call.update(kwargs)
        return receipt

    def compose_runtime(**kwargs: object) -> object:
        composition_call.update(kwargs)
        return built_runtime

    monkeypatch.setattr("aichiver.settings.authoring_settings", lambda: settings)
    monkeypatch.setattr(
        authoring_composition,
        "project_direct_authoring_capabilities",
        lambda **_kwargs: capabilities,
    )
    monkeypatch.setattr(
        "aichiver.site_ai.authoring.preflight.report.build_site_ai_agent_preflight",
        build_preflight,
    )
    monkeypatch.setattr(
        authoring_composition,
        "compose_authoring_runtime",
        compose_runtime,
    )

    result = authoring_composition.build_authoring_runtime(inputs=inputs)

    assert result is built_runtime
    assert preflight_call == {
        "capabilities": capabilities,
        "authoring_cgroup_root": settings.site_ai_authoring_cgroup_root,
    }
    assert composition_call["inputs"] is inputs
    assert composition_call["preflight_receipt"] is receipt
    config = composition_call["config"]
    assert isinstance(config, AuthoringConfig)
    assert config.capabilities is capabilities


def test_disabled_learning_is_status_only_and_model_free() -> None:
    runtime = DisabledLearningRuntime()

    status = runtime.status_snapshot()
    assert status.available is True
    assert status.ready is False
    assert status.disabled is True

    runtime.close()
    runtime.close()
    assert runtime.status_snapshot().state == "stopped"


def test_governance_and_disabled_learning_do_not_import_optional_implementations() -> (
    None
):
    governance_source = Path(
        __import__(
            "aichiver.composition.governance",
            fromlist=["__file__"],
        ).__file__
    ).read_text(encoding="utf-8")
    learning_source = Path(
        __import__(
            "aichiver.composition.learning",
            fromlist=["__file__"],
        ).__file__
    ).read_text(encoding="utf-8")

    assert "agent_workflow_adapter" not in governance_source
    assert "aichiver." + "ai" not in learning_source
    assert "online_model" not in learning_source
    assert "calibration" not in learning_source


@pytest.mark.parametrize(
    "policy",
    (_validation_failure_policy, _activation_failure_policy),
)
def test_package_contract_failures_request_revision(policy: object) -> None:
    assert callable(policy)
    assert policy(WorkerExecutionError("PackageContractError", "bad package")) == (
        "revise"
    )
    assert (
        policy(WorkerExecutionError("PackageReturnContractError", "bad return"))
        == "revise"
    )


@pytest.mark.parametrize(
    "policy",
    (_validation_failure_policy, _activation_failure_policy),
)
def test_worker_or_infrastructure_failures_retry(policy: object) -> None:
    assert callable(policy)
    assert policy(WorkerCrashed("worker disappeared")) == "retry"
    assert policy(WorkerExecutionError("OperationalError", "database down")) == (
        "retry"
    )
