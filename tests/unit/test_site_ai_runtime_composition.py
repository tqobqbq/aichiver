from __future__ import annotations

from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from webarchiver.route_packages.gates import (
    ExecutionGateQuarantine,
    GateBackendError,
    InProcessGateBackend,
)
from webarchiver.route_packages.execution_context import (
    bind_execution_scope,
    current_execution_scope,
)
from webarchiver.route_packages.routing import ExecutionGateController
from webarchiver.site_ai.agent_workflow_adapter import TargetCatalogLimits
from webarchiver.site_ai.candidate_store import CandidateStore
from webarchiver.site_ai.db_broker import SqlPolicyError
from webarchiver.site_ai.invocation_supervisor import (
    InvocationFailed,
    InvocationStartupUnavailable,
    IsolationUnavailable,
)
from webarchiver.site_ai.lifecycle_executor import (
    ValidationPlanEvidenceMissing,
    ValidationTargetEvidenceMissing,
)
from webarchiver.site_ai.limits import LifecycleLimits
from webarchiver.site_ai.package_layout import PackageLayout
from webarchiver.site_ai.package_releases import PackageReleaseStore
from webarchiver.site_ai.package_repository import PackageRepository
from webarchiver.site_ai.review_assets import ApprovedKnowledgeSnapshot
from webarchiver.site_ai.runtime_composition import (
    ProductionPackageDrainer,
    _prepare_failure_policy,
    _validation_failure_policy,
    compose_production_site_ai_runtime,
)


class _ReleaseFailingLease:
    def __init__(self, lease) -> None:
        self._lease = lease

    def __getattr__(self, name: str):
        return getattr(self._lease, name)

    def release(self) -> None:
        self._lease.release()
        raise GateBackendError("package gate release is indeterminate")


class _ReleaseFailingBackend(InProcessGateBackend):
    def acquire_exclusive(self, key, *, timeout=None):
        lease = super().acquire_exclusive(key, timeout=timeout)
        return None if lease is None else _ReleaseFailingLease(lease)


def test_composition_reuses_one_execution_spine(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project = tmp_path / "project"
    default_package = project / "scripts" / "site_packages" / "0"
    default_package.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default_package,
        project_root=project,
    )
    repository = PackageRepository(layout)
    releases = PackageReleaseStore(layout, repository)
    candidates = CandidateStore(layout.candidates)
    quarantine = ExecutionGateQuarantine()
    gate = InProcessGateBackend()
    controller = ExecutionGateController(gate, quarantine=quarantine)
    supervisor = SimpleNamespace()
    context_factory = lambda **_kwargs: None
    validation_transaction_scope = lambda _limits: nullcontext(SimpleNamespace())
    activation_transaction_scope = lambda _limits, _package_id: nullcontext(
        SimpleNamespace()
    )
    execution = SimpleNamespace(
        releases=releases,
        quarantine=quarantine,
        gate_backend=gate,
        supervisor=supervisor,
        context_factory=context_factory,
        validation_transaction_scope=validation_transaction_scope,
        activation_transaction_scope=activation_transaction_scope,
        admissions=SimpleNamespace(),
        execution_scope=controller.execution_scope,
    )
    limits = LifecycleLimits(
        validation={
            "wall_seconds": 1.0,
            "memory_bytes": 1,
            "pids": 1,
            "scratch_bytes": 1,
            "result_bytes": 1,
            "log_bytes": 1,
            "rpc_bytes": 1,
        },
        runtime={
            "wall_seconds": 1.0,
            "memory_bytes": 1,
            "pids": 1,
            "scratch_bytes": 1,
            "result_bytes": 1,
            "log_bytes": 1,
            "rpc_bytes": 1,
        },
    )
    reference = tmp_path / "agent-reference"
    reference.mkdir()
    reference_sha256 = "f" * 64
    approved_snapshot = ApprovedKnowledgeSnapshot.empty()

    observed_limit_scopes: list[object] = []

    def global_limits():
        scope = current_execution_scope()
        scope.assert_active()
        observed_limit_scopes.append(scope)
        return limits

    runtime = compose_production_site_ai_runtime(
        execution=execution,  # type: ignore[arg-type]
        session_factory=lambda: SimpleNamespace(),  # type: ignore[arg-type]
        layout=layout,
        repository=repository,
        releases=releases,
        candidates=candidates,
        global_limits=global_limits,
        agent_run_root=tmp_path / "agent-runs",
        authoring_cgroup_root=tmp_path / "cgroup",
        authoring_cleanup_seconds=1.0,
        owner="worker-1",
        claim_ttl=timedelta(minutes=5),
        gate_timeout=1.0,
        reconcile_interval=1.0,
        catalog_limits=TargetCatalogLimits(),
        repo_root=project,
        agent_reference_root=reference,
        agent_reference_sha256=reference_sha256,
        approved_knowledge_snapshot=approved_snapshot,
    )

    assert runtime.execution is execution
    assert runtime.validation.gate_backend is gate
    assert runtime.activation.gate_backend is gate
    assert runtime.validation.quarantine is quarantine
    assert runtime.activation.quarantine is quarantine
    assert runtime.validation.supervisor is supervisor
    assert runtime.activation.supervisor is supervisor
    assert runtime.validation.transaction_scope is validation_transaction_scope
    assert runtime.activation.transaction_scope is activation_transaction_scope
    assert runtime.runner.repository is repository
    assert runtime.runner.releases is releases
    assert runtime.runner.candidates is candidates
    assert runtime.frontier_runner.package_execution is execution
    assert runtime.plan_runner._package_execution is execution
    assert runtime.archive_service.frontier_runner is runtime.frontier_runner
    assert runtime.console_service.repository is repository
    assert runtime.console_service.releases is releases
    assert runtime.console_service.candidates is candidates
    assert runtime.console_service._command_provider() is runtime.runner
    assert runtime.delete_coordinator.session_factory is runtime.session_scope
    assert runtime.delete_coordinator.drainer.execution is execution
    assert runtime.delete_coordinator.snapshots.releases is releases
    assert runtime.delete_coordinator.assets.repository is repository
    assert runtime.delete_coordinator.assets.releases is releases
    assert runtime.delete_coordinator.assets.candidates is candidates
    assert runtime.reconciler.deletion_reconciler is runtime.delete_coordinator
    assert runtime.runner.generator._global_limits is runtime.validation.global_limits
    assert runtime.runner.generator._agent_reference_root == reference
    assert runtime.runner.generator._agent_reference_sha256 == reference_sha256
    assert runtime.runner.generator.approved_knowledge_snapshot is approved_snapshot

    assert runtime.validation.global_limits() is limits
    first_scope = observed_limit_scopes[-1]
    with execution.execution_scope() as outer_scope:
        assert outer_scope.can_execute
        with bind_execution_scope(outer_scope):
            assert runtime.validation.global_limits() is limits
            assert observed_limit_scopes[-1] is outer_scope
    assert observed_limit_scopes == [first_scope, outer_scope]

    events: list[str] = []
    deletion = SimpleNamespace(failures=())
    workflow = SimpleNamespace(failures=())
    storage = SimpleNamespace(failures=())
    monkeypatch.setattr(
        runtime.delete_coordinator,
        "reconcile",
        lambda: events.append("delete") or deletion,
    )
    monkeypatch.setattr(
        runtime.runner,
        "reconcile",
        lambda: events.append("workflow") or workflow,
    )
    monkeypatch.setattr(
        runtime.runner,
        "reconcile_storage",
        lambda: events.append("storage") or storage,
    )

    report = runtime.reconciler.reconcile_once()

    assert events == ["delete", "workflow", "storage"]
    assert report.deletions is deletion
    assert report.workflows is workflow
    assert report.storage is storage


def _drainer(backend: InProcessGateBackend):
    quarantine = ExecutionGateQuarantine()
    controller = ExecutionGateController(backend, quarantine=quarantine)
    execution = SimpleNamespace(
        gate_backend=backend,
        quarantine=quarantine,
        execution_scope=controller.execution_scope,
    )
    return ProductionPackageDrainer(execution, timeout=1.0), quarantine


def test_package_drainer_does_not_quarantine_an_ordinary_body_failure() -> None:
    drainer, quarantine = _drainer(InProcessGateBackend())

    with pytest.raises(ValueError, match="ordinary conflict"):
        with drainer.drain((1,)):
            raise ValueError("ordinary conflict")

    assert quarantine.poisoned is False


def test_package_drainer_quarantines_an_indeterminate_gate_release() -> None:
    drainer, quarantine = _drainer(_ReleaseFailingBackend())

    with pytest.raises(BaseExceptionGroup) as raised:
        with drainer.drain((1,)):
            pass

    assert raised.value.subgroup(GateBackendError) is not None
    assert quarantine.poisoned is True
    assert quarantine.held_count == 2


@pytest.mark.parametrize(
    "policy",
    (_validation_failure_policy, _prepare_failure_policy),
)
def test_platform_failure_wins_over_authored_failure_in_mixed_group(policy) -> None:
    failure = ExceptionGroup(
        "mixed",
        [
            InvocationFailed("package failed"),
            SqlPolicyError("package SQL was rejected"),
            IsolationUnavailable("cgroup liveness is unknown"),
        ],
    )

    assert policy(failure) == "retry"


def test_missing_target_evidence_is_an_authored_revision() -> None:
    assert (
        _validation_failure_policy(ValidationTargetEvidenceMissing("missing"))
        == "revise"
    )


def test_missing_plan_evidence_is_an_authored_revision() -> None:
    assert (
        _validation_failure_policy(ValidationPlanEvidenceMissing("missing")) == "revise"
    )


@pytest.mark.parametrize(
    "message",
    (
        "RuntimeError: timeout: HTTP helper timed out",
        "RuntimeError: network_error: HTTP helper failed",
        "RuntimeError: http_failed: HTTP helper failed",
    ),
)
def test_transient_http_invocation_failure_retries_without_model(
    message: str,
) -> None:
    assert _validation_failure_policy(InvocationFailed(message)) == "retry"


def test_pre_handshake_startup_failure_retries_without_model() -> None:
    failure = InvocationStartupUnavailable(
        "package child exited before control handshake; child_exit=exit_nonzero"
    )

    assert _validation_failure_policy(failure) == "retry"


@pytest.mark.parametrize(
    "message",
    (
        "RuntimeError: blocked_url: HTTP target is blocked",
        "RuntimeError: response_too_large: HTTP response exceeds rpc_bytes",
        "TimeoutError: candidate invocation byte ceiling reached",
    ),
)
def test_authored_or_policy_http_failure_still_requests_revision(
    message: str,
) -> None:
    assert _validation_failure_policy(InvocationFailed(message)) == "revise"
