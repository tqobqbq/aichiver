from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from threading import Lock
from typing import TypeVar

from aichiver.composition.authoring import build_authoring_runtime
from aichiver.composition.execution import compose_execution_runtime
from aichiver.composition.governance import build_governance_runtime
from aichiver.composition.learning import build_disabled_learning_runtime
from aichiver.composition.lifecycle import RuntimeLifecycle, RuntimeUnavailable
from aichiver.composition.package_inputs import (
    PackageCompositionInputs,
    PackageStorageInputs,
    build_package_inputs,
    build_package_storage_inputs,
)
from aichiver.composition.package_bootstrap import (
    bootstrap_execution_package_sources,
)
from aichiver.composition.status import RuntimeStatus
from aichiver.site_ai.runtime.frontend import FrontendReleaseRepository
from aichiver.site_ai.runtime.worker import TrustedPackageWorker

RuntimeT = TypeVar("RuntimeT")
RuntimeBuilder = Callable[[], RuntimeT]
GovernanceBuilder = Callable[[object | None], RuntimeT]


@dataclass(frozen=True, slots=True)
class RuntimeSlots:
    execution: RuntimeLifecycle[object]
    learning: RuntimeLifecycle[object]
    governance: RuntimeLifecycle[object]
    authoring: RuntimeLifecycle[object]


class ApiRuntimeManager:
    """Own four independently available runtime slots for one API process."""

    def __init__(self, slots: RuntimeSlots) -> None:
        if not isinstance(slots, RuntimeSlots):
            raise TypeError("slots must be RuntimeSlots")
        self._slots = slots

    async def start(self) -> None:
        started: list[RuntimeLifecycle[object]] = []
        try:
            for slot in (
                self._slots.execution,
                self._slots.learning,
                self._slots.authoring,
                self._slots.governance,
            ):
                await slot.start()
                started.append(slot)
        except BaseException as failure:
            cleanup_failures = await _stop_slots(reversed(started))
            for cleanup_failure in cleanup_failures:
                failure.add_note(
                    "runtime cleanup after startup failure also failed: "
                    f"{type(cleanup_failure).__name__}"
                )
            raise

    async def stop(self) -> None:
        failures = await _stop_slots(
            (
                self._slots.governance,
                self._slots.authoring,
                self._slots.learning,
                self._slots.execution,
            )
        )
        if failures:
            raise ExceptionGroup("API runtime shutdown failed", failures)

    def require_execution(self) -> object:
        return self._slots.execution.require()

    def require_learning(self) -> object:
        return self._slots.learning.require()

    def require_governance(self) -> object:
        return self._slots.governance.require()

    def require_authoring(self) -> object:
        runtime = self._slots.authoring.require()
        if not _runtime_instance_status(runtime).ready:
            raise RuntimeUnavailable("authoring runtime preflight is not ready")
        return runtime

    def status_snapshot(self) -> dict[str, object]:
        return {
            "profile": "aichiver-runtime-slots-v1",
            "execution": _runtime_status(self._slots.execution).to_dict(),
            "learning": _runtime_status(self._slots.learning).to_dict(),
            "governance": _runtime_status(self._slots.governance).to_dict(),
            "authoring": _runtime_status(self._slots.authoring).to_dict(),
        }

    def authoring_preflight_snapshot(self) -> dict[str, object]:
        try:
            runtime = self._slots.authoring.require()
        except RuntimeUnavailable:
            status = self._slots.authoring.status_snapshot()
            return {
                "profile": "aichiver-site-ai-agent-preflight-v1",
                "status": "not_ready",
                "checks": {},
                "reasons": ["authoring runtime is unavailable"],
                "error_kind": status.error_kind,
            }
        snapshot = runtime.preflight_snapshot()
        if not isinstance(snapshot, dict):
            raise TypeError("authoring preflight_snapshot() must return a dict")
        return deepcopy(snapshot)


def compose_api_runtime_manager(
    *,
    execution_builder: RuntimeBuilder[object],
    learning_builder: RuntimeBuilder[object],
    authoring_builder: RuntimeBuilder[object],
    governance_builder: GovernanceBuilder[object],
) -> ApiRuntimeManager:
    for name, builder in (
        ("execution", execution_builder),
        ("learning", learning_builder),
        ("authoring", authoring_builder),
        ("governance", governance_builder),
    ):
        if not callable(builder):
            raise TypeError(f"{name}_builder must be callable")

    authoring = RuntimeLifecycle(
        plane="authoring",
        builder=authoring_builder,
        validator=_validate_authoring_runtime,
    )

    def build_governance() -> object:
        try:
            authoring_runtime = authoring.require()
        except RuntimeUnavailable:
            generator = None
        else:
            generator = (
                getattr(authoring_runtime, "generator")
                if _runtime_instance_status(authoring_runtime).ready
                else None
            )
        return governance_builder(generator)

    governance = RuntimeLifecycle(
        plane="governance",
        builder=build_governance,
        validator=lambda runtime: _validate_runtime(
            runtime,
            "workflow",
            "console",
            "reconciler",
        ),
        prepare=_start_governance,
        closer=_stop_governance,
    )
    return ApiRuntimeManager(
        RuntimeSlots(
            execution=RuntimeLifecycle(
                plane="execution",
                builder=execution_builder,
                validator=lambda runtime: _validate_runtime(
                    runtime,
                    "execution_scope",
                    "archive_service",
                    "frontier_runner",
                    "periodic_runner",
                    "frontend_runtime",
                    "package_render_service",
                ),
            ),
            learning=RuntimeLifecycle(
                plane="learning",
                builder=learning_builder,
                validator=lambda runtime: _validate_runtime(
                    runtime,
                    "predict",
                    "record",
                ),
            ),
            governance=governance,
            authoring=authoring,
        )
    )


def build_api_runtime_manager() -> ApiRuntimeManager:
    shared = _SharedPackageGraph(build_package_storage_inputs)

    def build_execution() -> object:
        from aichiver.settings import execution_settings

        storage = shared.storage()
        sources = bootstrap_execution_package_sources(
            layout=storage.layout,
            releases=storage.releases,
        )
        return compose_execution_runtime(
            layout=sources.layout,
            current_packages=sources.current_packages,
            sweep_min_round_interval_seconds=(
                execution_settings().sweep_min_round_interval_seconds
            ),
            operation_worker=shared.execution_worker(),
            frontend_repository=shared.frontend_repository(),
        )

    return compose_api_runtime_manager(
        execution_builder=build_execution,
        learning_builder=build_disabled_learning_runtime,
        authoring_builder=lambda: build_authoring_runtime(inputs=shared.inputs()),
        governance_builder=lambda generator: build_governance_runtime(
            inputs=shared.inputs(),
            operation_worker=shared.governance_worker(),
            generator=generator,
            frontend_repository=shared.frontend_repository(),
        ),
    )


class _SharedPackageGraph:
    def __init__(self, storage_builder: Callable[[], PackageStorageInputs]) -> None:
        self._storage_builder = storage_builder
        self._lock = Lock()
        self._storage: PackageStorageInputs | None = None
        self._inputs: PackageCompositionInputs | None = None
        self._execution_worker: TrustedPackageWorker | None = None
        self._governance_worker: TrustedPackageWorker | None = None
        self._frontend_repository: FrontendReleaseRepository | None = None

    def storage(self) -> PackageStorageInputs:
        with self._lock:
            return self._storage_locked()

    def inputs(self) -> PackageCompositionInputs:
        with self._lock:
            inputs = self._inputs
            if inputs is None:
                inputs = build_package_inputs(storage=self._storage_locked())
                self._inputs = inputs
            return inputs

    def _storage_locked(self) -> PackageStorageInputs:
        storage = self._storage
        if storage is None:
            storage = self._storage_builder()
            self._storage = storage
        return storage

    def execution_worker(self) -> TrustedPackageWorker:
        with self._lock:
            worker = self._execution_worker
            if worker is None:
                worker = TrustedPackageWorker()
                self._execution_worker = worker
            return worker

    def governance_worker(self) -> TrustedPackageWorker:
        with self._lock:
            worker = self._governance_worker
            if worker is None:
                worker = TrustedPackageWorker(
                    target=(
                        "aichiver.site_ai.runtime.governance_entrypoint:"
                        "dispatch_governance_envelope"
                    )
                )
                self._governance_worker = worker
            return worker

    def frontend_repository(self) -> FrontendReleaseRepository:
        with self._lock:
            repository = self._frontend_repository
            if repository is None:
                repository = FrontendReleaseRepository()
                self._frontend_repository = repository
            return repository


def _validate_runtime(runtime: object, *attributes: str) -> None:
    if runtime is None:
        raise TypeError("runtime builder returned None")
    for attribute in attributes:
        if getattr(runtime, attribute, None) is None:
            raise TypeError(f"runtime builder omitted {attribute}")
    if not callable(getattr(runtime, "status_snapshot", None)):
        raise TypeError("runtime must define status_snapshot()")
    if not callable(getattr(runtime, "close", None)):
        raise TypeError("runtime must define close()")


def _validate_authoring_runtime(runtime: object) -> None:
    _validate_runtime(runtime)
    if not callable(getattr(runtime, "preflight_snapshot", None)):
        raise TypeError("authoring runtime must define preflight_snapshot()")
    if (
        _runtime_instance_status(runtime).ready
        and getattr(runtime, "generator", None) is None
    ):
        raise TypeError("a ready authoring runtime must define generator")


async def _start_governance(runtime: object) -> None:
    start = getattr(runtime, "start", None)
    if not callable(start):
        raise TypeError("governance runtime must define start()")
    await start()


async def _stop_governance(runtime: object) -> None:
    stop = getattr(runtime, "stop", None)
    if not callable(stop):
        raise TypeError("governance runtime must define stop()")
    await stop()


def _runtime_status(lifecycle: RuntimeLifecycle[object]) -> RuntimeStatus:
    try:
        runtime = lifecycle.require()
    except RuntimeUnavailable:
        return lifecycle.status_snapshot()
    return _runtime_instance_status(runtime)


def _runtime_instance_status(runtime: object) -> RuntimeStatus:
    status = runtime.status_snapshot()
    if not isinstance(status, RuntimeStatus):
        raise TypeError("runtime status_snapshot() must return RuntimeStatus")
    return status


async def _stop_slots(
    slots: object,
) -> list[BaseException]:
    failures: list[BaseException] = []
    for slot in slots:
        try:
            await slot.stop()
        except BaseException as failure:
            failures.append(failure)
    return failures


__all__ = [
    "ApiRuntimeManager",
    "RuntimeSlots",
    "build_api_runtime_manager",
    "compose_api_runtime_manager",
]
