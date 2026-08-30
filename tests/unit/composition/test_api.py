from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

import aichiver.composition.api as api_composition
from aichiver.composition.api import compose_api_runtime_manager
from aichiver.composition.package_inputs import compose_package_storage_inputs
from aichiver.composition.governance import UnavailablePackageGenerator
from aichiver.composition.learning import DisabledLearningRuntime
from aichiver.composition.lifecycle import RuntimeUnavailable
from aichiver.composition.status import RuntimeStatus
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.settings import Settings


class _Runtime:
    def __init__(self, plane: str, **services: object) -> None:
        self.plane = plane
        self.closed = 0
        self.close_error: BaseException | None = None
        for name, service in services.items():
            setattr(self, name, service)

    def status_snapshot(self) -> RuntimeStatus:
        return RuntimeStatus(
            plane=self.plane,  # type: ignore[arg-type]
            state="stopped" if self.closed else "ready",
            available=not self.closed,
            ready=not self.closed,
        )

    def close(self) -> None:
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error

    def preflight_snapshot(self) -> dict[str, object]:
        return {
            "profile": "aichiver-site-ai-agent-preflight-v1",
            "status": "ready",
            "checks": {"cli_provider_ready": True},
            "reasons": ["site-ai agent generation preflight is ready"],
        }


class _GovernanceRuntime(_Runtime):
    def __init__(self, *, degraded: bool = False) -> None:
        super().__init__(
            "governance",
            workflow=object(),
            console=object(),
            reconciler=object(),
        )
        self.started = 0
        self.stopped = 0
        self.degraded = degraded

    async def start(self) -> None:
        self.started += 1

    async def stop(self) -> None:
        self.stopped += 1
        self.closed += 1

    def status_snapshot(self) -> RuntimeStatus:
        if self.closed:
            return super().status_snapshot()
        return RuntimeStatus(
            plane="governance",
            state="ready",
            available=True,
            ready=not self.degraded,
            degraded=self.degraded,
            error_kind="ConnectionError" if self.degraded else None,
        )


class _DegradedLearningRuntime(_Runtime):
    def __init__(self) -> None:
        super().__init__("learning")

    def predict(self, _features: object) -> None:
        return None

    def record(self, _features: object, _reward: float) -> None:
        return None

    def status_snapshot(self) -> RuntimeStatus:
        if self.closed:
            return super().status_snapshot()
        return RuntimeStatus(
            plane="learning",
            state="ready",
            available=True,
            ready=False,
            degraded=True,
            error_kind="RuntimeError",
        )


class _PreflightBlockedAuthoring(_Runtime):
    def __init__(self) -> None:
        super().__init__("authoring", generator=object())

    def status_snapshot(self) -> RuntimeStatus:
        if self.closed:
            return super().status_snapshot()
        return RuntimeStatus(
            plane="authoring",
            state="unavailable",
            available=False,
            ready=False,
        )

    def preflight_snapshot(self) -> dict[str, object]:
        return {
            "profile": "aichiver-site-ai-agent-preflight-v1",
            "status": "not_ready",
            "checks": {"cli_provider_ready": False},
            "reasons": ["CLI agent provider is unavailable"],
        }


def _execution_runtime() -> _Runtime:
    return _Runtime(
        "execution",
        execution_scope=lambda: None,
        archive_service=object(),
        frontier_runner=object(),
        periodic_runner=object(),
        frontend_runtime=object(),
        package_render_service=object(),
    )


def _authoring_runtime() -> _Runtime:
    return _Runtime("authoring", generator=object())


def test_authoring_failure_is_isolated_from_execution_and_governance() -> None:
    execution = _execution_runtime()
    learning = DisabledLearningRuntime()
    governance = _GovernanceRuntime()
    received_generators: list[object | None] = []

    def unavailable_authoring() -> object:
        raise RuntimeError("provider is unavailable")

    def build_governance(generator: object | None) -> object:
        received_generators.append(generator)
        return governance

    manager = compose_api_runtime_manager(
        execution_builder=lambda: execution,
        learning_builder=lambda: learning,
        authoring_builder=unavailable_authoring,
        governance_builder=build_governance,
    )

    asyncio.run(manager.start())

    assert manager.require_execution() is execution
    assert manager.require_governance() is governance
    with pytest.raises(RuntimeUnavailable):
        manager.require_authoring()
    assert received_generators == [None]
    assert manager.status_snapshot() == {
        "profile": "aichiver-runtime-slots-v1",
        "execution": execution.status_snapshot().to_dict(),
        "learning": learning.status_snapshot().to_dict(),
        "governance": governance.status_snapshot().to_dict(),
        "authoring": RuntimeStatus(
            plane="authoring",
            state="unavailable",
            available=False,
            ready=False,
            error_kind="RuntimeError",
        ).to_dict(),
    }
    assert manager.authoring_preflight_snapshot() == {
        "profile": "aichiver-site-ai-agent-preflight-v1",
        "status": "not_ready",
        "checks": {},
        "reasons": ["authoring runtime is unavailable"],
        "error_kind": "RuntimeError",
    }

    asyncio.run(manager.stop())
    assert governance.stopped == 1
    assert execution.closed == 1


def test_governance_degradation_does_not_change_execution_readiness() -> None:
    execution = _execution_runtime()
    governance = _GovernanceRuntime(degraded=True)
    manager = compose_api_runtime_manager(
        execution_builder=lambda: execution,
        learning_builder=DisabledLearningRuntime,
        authoring_builder=_authoring_runtime,
        governance_builder=lambda _generator: governance,
    )

    asyncio.run(manager.start())
    snapshot = manager.status_snapshot()

    assert snapshot["execution"]["ready"] is True
    assert snapshot["governance"]["ready"] is False
    assert snapshot["governance"]["degraded"] is True
    assert manager.require_execution() is execution
    asyncio.run(manager.stop())


def test_learning_degradation_does_not_change_execution_readiness() -> None:
    execution = _execution_runtime()
    learning = _DegradedLearningRuntime()
    manager = compose_api_runtime_manager(
        execution_builder=lambda: execution,
        learning_builder=lambda: learning,
        authoring_builder=_authoring_runtime,
        governance_builder=lambda _generator: _GovernanceRuntime(),
    )

    asyncio.run(manager.start())
    snapshot = manager.status_snapshot()

    assert snapshot["execution"]["available"] is True
    assert snapshot["execution"]["ready"] is True
    assert snapshot["learning"]["available"] is True
    assert snapshot["learning"]["ready"] is False
    assert snapshot["learning"]["degraded"] is True
    assert manager.require_execution() is execution
    asyncio.run(manager.stop())


def test_failed_authoring_preflight_withholds_generator_and_generation() -> None:
    authoring = _PreflightBlockedAuthoring()
    received_generators: list[object | None] = []
    manager = compose_api_runtime_manager(
        execution_builder=_execution_runtime,
        learning_builder=DisabledLearningRuntime,
        authoring_builder=lambda: authoring,
        governance_builder=lambda generator: (
            received_generators.append(generator) or _GovernanceRuntime()
        ),
    )
    asyncio.run(manager.start())

    snapshot = manager.status_snapshot()
    assert snapshot["execution"]["ready"] is True
    assert snapshot["authoring"] == authoring.status_snapshot().to_dict()
    assert received_generators == [None]
    with pytest.raises(RuntimeUnavailable, match="preflight"):
        manager.require_authoring()
    assert manager.authoring_preflight_snapshot()["reasons"] == [
        "CLI agent provider is unavailable"
    ]

    asyncio.run(manager.stop())


def test_authoring_preflight_facade_returns_a_defensive_snapshot() -> None:
    authoring = _authoring_runtime()
    manager = compose_api_runtime_manager(
        execution_builder=_execution_runtime,
        learning_builder=DisabledLearningRuntime,
        authoring_builder=lambda: authoring,
        governance_builder=lambda _generator: _GovernanceRuntime(),
    )
    asyncio.run(manager.start())

    snapshot = manager.authoring_preflight_snapshot()
    checks = snapshot["checks"]
    assert isinstance(checks, dict)
    checks["cli_provider_ready"] = False

    assert manager.authoring_preflight_snapshot()["checks"] == {
        "cli_provider_ready": True,
    }
    asyncio.run(manager.stop())


def test_default_api_composition_builds_shared_resources_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"storage": 0, "inputs": 0, "worker": 0, "frontend": 0}
    package_storage = SimpleNamespace(
        session_factory=object(),
        layout=object(),
        repository=object(),
        exports=object(),
    )
    inputs = SimpleNamespace(
        session_factory=package_storage.session_factory,
        layout=package_storage.layout,
        repository=package_storage.repository,
        exports=package_storage.exports,
        workspaces=object(),
        knowledge_proposals=object(),
    )
    execution_worker = object()
    governance_worker = object()
    frontend_repository = object()
    current_packages = object()
    execution = _execution_runtime()
    authoring = _authoring_runtime()
    governance = _GovernanceRuntime()
    received: dict[str, object] = {}

    def build_storage() -> object:
        calls["storage"] += 1
        return package_storage

    def build_inputs(*, storage: object) -> object:
        assert storage is package_storage
        calls["inputs"] += 1
        return inputs

    def build_execution_worker() -> object:
        calls["worker"] += 1
        return execution_worker

    def build_governance_worker() -> object:
        calls["worker"] += 1
        return governance_worker

    def build_frontend_repository() -> object:
        calls["frontend"] += 1
        return frontend_repository

    def bootstrap_execution_package_sources(**kwargs: object) -> object:
        assert kwargs["layout"] is package_storage.layout
        assert kwargs["releases"] is package_storage.exports
        assert kwargs["session_factory"] is package_storage.session_factory
        assert isinstance(kwargs["application_deployment_revision"], str)
        return SimpleNamespace(
            layout=package_storage.layout,
            current_packages=current_packages,
        )

    def compose_execution_runtime(**kwargs: object) -> object:
        received["execution_worker"] = kwargs["operation_worker"]
        received["execution_frontend"] = kwargs["frontend_repository"]
        received["execution_current"] = kwargs["current_packages"]
        return execution

    def build_authoring_runtime(*, inputs: object) -> object:
        received["authoring_inputs"] = inputs
        return authoring

    def build_governance_runtime(**kwargs: object) -> object:
        received["governance_inputs"] = kwargs["inputs"]
        received["governance_worker"] = kwargs["operation_worker"]
        received["governance_frontend"] = kwargs["frontend_repository"]
        received["governance_generator"] = kwargs["generator"]
        return governance

    monkeypatch.setattr(
        api_composition,
        "build_package_storage_inputs",
        build_storage,
    )
    monkeypatch.setattr(api_composition, "build_package_inputs", build_inputs)
    monkeypatch.setattr(
        api_composition,
        "build_execution_worker",
        build_execution_worker,
    )
    monkeypatch.setattr(
        api_composition,
        "build_governance_worker",
        build_governance_worker,
    )
    monkeypatch.setattr(
        api_composition,
        "FrontendReleaseRepository",
        build_frontend_repository,
    )
    monkeypatch.setattr(
        api_composition,
        "bootstrap_execution_package_sources",
        bootstrap_execution_package_sources,
    )
    monkeypatch.setattr(
        api_composition,
        "compose_execution_runtime",
        compose_execution_runtime,
    )
    monkeypatch.setattr(
        api_composition,
        "build_authoring_runtime",
        build_authoring_runtime,
    )
    monkeypatch.setattr(
        api_composition,
        "build_governance_runtime",
        build_governance_runtime,
    )
    monkeypatch.setattr(
        "aichiver.settings.get_settings",
        lambda: Settings(_env_file=None, sweep_min_round_interval_seconds=0.0),
    )

    manager = api_composition.build_api_runtime_manager()
    asyncio.run(manager.start())

    assert calls == {"storage": 1, "inputs": 1, "worker": 2, "frontend": 1}
    assert received == {
        "execution_worker": execution_worker,
        "execution_frontend": frontend_repository,
        "execution_current": current_packages,
        "authoring_inputs": inputs,
        "governance_inputs": inputs,
        "governance_worker": governance_worker,
        "governance_frontend": frontend_repository,
        "governance_generator": authoring.generator,
    }
    asyncio.run(manager.stop())


def test_default_api_execution_does_not_initialize_candidate_storage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    default_package = project / "scripts" / "site_packages" / "0"
    default_package.mkdir(parents=True)
    default_package.joinpath("router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default_package,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    storage = compose_package_storage_inputs(
        session_factory=lambda: None,  # type: ignore[arg-type]
        layout=layout,
        repository=repository,
        exports=CommitExportStore(layout, repository),
    )
    execution = _execution_runtime()
    candidate_attempts = 0

    def fail_candidate_storage(*, storage: object) -> None:
        nonlocal candidate_attempts
        assert storage is not None
        candidate_attempts += 1
        raise RuntimeError("candidate storage is unavailable")

    monkeypatch.setattr(
        api_composition,
        "build_package_storage_inputs",
        lambda: storage,
    )
    monkeypatch.setattr(
        api_composition,
        "compose_execution_runtime",
        lambda **_kwargs: execution,
    )
    monkeypatch.setattr(api_composition, "build_package_inputs", fail_candidate_storage)
    monkeypatch.setattr(
        "aichiver.settings.get_settings",
        lambda: Settings(_env_file=None, sweep_min_round_interval_seconds=0.0),
    )

    manager = api_composition.build_api_runtime_manager()
    asyncio.run(manager.start())
    snapshot = manager.status_snapshot()

    assert manager.require_execution() is execution
    assert snapshot["execution"]["ready"] is True
    assert snapshot["authoring"]["state"] == "unavailable"
    assert snapshot["authoring"]["error_kind"] == "RuntimeError"
    assert snapshot["governance"]["state"] == "unavailable"
    assert snapshot["governance"]["error_kind"] == "RuntimeError"
    assert candidate_attempts == 2

    asyncio.run(manager.stop())


def test_shutdown_attempts_every_slot_after_one_close_failure() -> None:
    execution = _execution_runtime()
    learning = DisabledLearningRuntime()
    authoring = _authoring_runtime()
    authoring.close_error = OSError("authoring close failed")
    governance = _GovernanceRuntime()
    manager = compose_api_runtime_manager(
        execution_builder=lambda: execution,
        learning_builder=lambda: learning,
        authoring_builder=lambda: authoring,
        governance_builder=lambda _generator: governance,
    )
    asyncio.run(manager.start())

    with pytest.raises(ExceptionGroup, match="API runtime shutdown failed"):
        asyncio.run(manager.stop())

    assert governance.stopped == 1
    assert authoring.closed == 1
    assert learning.status_snapshot().state == "stopped"
    assert execution.closed == 1


def test_governance_fallback_generator_fails_explicitly() -> None:
    generator = UnavailablePackageGenerator()

    with pytest.raises(RuntimeError, match="generation is unavailable"):
        generator.select_target(object())  # type: ignore[arg-type]
