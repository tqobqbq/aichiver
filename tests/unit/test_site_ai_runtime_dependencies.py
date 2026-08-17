from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from psycopg.conninfo import conninfo_to_dict

from webarchiver.route_packages.execution_context import current_execution_scope
from webarchiver.route_packages.gates import (
    ExecutionGateQuarantine,
    InProcessGateBackend,
)
from webarchiver.settings import Settings
from webarchiver.site_ai import runtime_dependencies as dependencies
from webarchiver.site_ai.invocation_supervisor import (
    InvocationFailed,
    InvocationStartupUnavailable,
    IsolationUnavailable,
)
from webarchiver.site_ai.package_tree import PackageTree, PackageTreeError
from webarchiver.site_ai.runtime_limits import RuntimeLimitSettingError


def test_startup_artifact_sentinel_uses_the_bootstrap_lease_and_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    expected_storage = object()

    class Lease:
        def assert_held(self) -> None:
            events.append("lease-held")

    lease = Lease()

    class Db:
        def __enter__(self):
            events.append("session-enter")
            return self

        def rollback(self) -> None:
            events.append("session-rollback")

        def __exit__(self, *_args):
            events.append("session-exit")

    def session_factory(**kwargs):
        scope = kwargs.pop("execution_scope")
        assert kwargs == {}
        assert scope.can_execute is True
        assert current_execution_scope() is scope
        events.append("session-create")
        return Db()

    def require(db, *, storage):
        assert isinstance(db, Db)
        assert storage is expected_storage
        current_execution_scope().assert_active()
        events.append("sentinel-verified")

    monkeypatch.setattr(dependencies, "require_empty_artifact", require)

    dependencies._require_startup_artifact_sentinel(
        lease=lease,  # type: ignore[arg-type]
        quarantine=ExecutionGateQuarantine(),
        session_factory=session_factory,
        storage_factory=lambda: (
            events.append("storage-create") or expected_storage
        ),
    )

    assert events == [
        "storage-create",
        "session-create",
        "session-enter",
        "lease-held",
        "sentinel-verified",
        "session-rollback",
        "lease-held",
        "session-exit",
    ]


def test_startup_recovery_verifies_artifact_sentinel_before_latch_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    session_factory = object()
    storage_factory = object()

    class Lease:
        def assert_held(self) -> None:
            events.append("lease-held")

        def recover_latch(self) -> None:
            events.append("latch-recovered")

        def release(self) -> None:
            events.append("lease-released")

    lease = Lease()
    backend = SimpleNamespace(
        acquire_bootstrap_exclusive=lambda *, timeout: (
            events.append(f"exclusive:{timeout}") or lease
        )
    )

    class Cursor:
        def execute(self, statement, parameters) -> None:
            assert "lock_timeout" in statement
            assert parameters[0].endswith("ms")
            events.append("lock-timeout")

        def close(self) -> None:
            events.append("cursor-closed")

    class Connection:
        autocommit = True

        def cursor(self):
            return Cursor()

        def rollback(self) -> None:
            events.append("connection-rollback")

        def close(self) -> None:
            events.append("connection-closed")

    connection = Connection()
    isolation = SimpleNamespace(
        cleanup_seconds=3.0,
        invocation_state_root=tmp_path / "state",
    )
    monkeypatch.setattr(
        dependencies,
        "_recover_startup_resources",
        lambda *_args, **_kwargs: events.append("resources-recovered") or (),
    )

    def verify_sentinel(**kwargs) -> None:
        assert kwargs == {
            "lease": lease,
            "quarantine": quarantine,
            "session_factory": session_factory,
            "storage_factory": storage_factory,
        }
        events.append("sentinel-verified")

    quarantine = ExecutionGateQuarantine()
    monkeypatch.setattr(
        dependencies,
        "_require_startup_artifact_sentinel",
        verify_sentinel,
    )
    def acquire_data_fence(current, fence) -> None:
        assert current is connection
        assert fence == dependencies.DataTransactionFence.validation()
        events.append("data-fence")

    monkeypatch.setattr(
        dependencies,
        "acquire_dbapi_data_transaction_fence",
        acquire_data_fence,
    )

    dependencies._recover_startup_boundary(
        gate_backend=backend,  # type: ignore[arg-type]
        quarantine=quarantine,
        control_connect=lambda: connection,
        isolation=isolation,  # type: ignore[arg-type]
        data_role="site_ai_data",
        session_factory=session_factory,  # type: ignore[arg-type]
        artifact_storage_factory=storage_factory,  # type: ignore[arg-type]
    )

    assert events.index("sentinel-verified") < events.index("data-fence")
    assert events.index("data-fence") < events.index("latch-recovered")
    assert events[-3:] == [
        "connection-rollback",
        "connection-closed",
        "lease-released",
    ]
    assert quarantine.poisoned is False


def test_missing_startup_artifact_sentinel_keeps_latch_closed_and_quarantined(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class Lease:
        def assert_held(self) -> None:
            events.append("lease-held")

        def recover_latch(self) -> None:
            events.append("unexpected-latch-recovery")

        def release(self) -> None:
            events.append("unexpected-lease-release")

    lease = Lease()
    backend = SimpleNamespace(
        acquire_bootstrap_exclusive=lambda *, timeout: lease
    )
    isolation = SimpleNamespace(
        cleanup_seconds=3.0,
        invocation_state_root=tmp_path / "state",
    )
    quarantine = ExecutionGateQuarantine()
    monkeypatch.setattr(
        dependencies,
        "_recover_startup_resources",
        lambda *_args, **_kwargs: (),
    )
    monkeypatch.setattr(
        dependencies,
        "_require_startup_artifact_sentinel",
        lambda **_kwargs: (_ for _ in ()).throw(
            RuntimeError("empty Artifact bootstrap has not been completed")
        ),
    )

    with pytest.raises(dependencies.ProductionRuntimeQuarantined) as raised:
        dependencies._recover_startup_boundary(
            gate_backend=backend,  # type: ignore[arg-type]
            quarantine=quarantine,
            control_connect=lambda: pytest.fail(
                "the final data fence must not open without the sentinel"
            ),
            isolation=isolation,  # type: ignore[arg-type]
            data_role="site_ai_data",
            session_factory=lambda **_kwargs: pytest.fail(
                "the patched verifier owns session construction"
            ),
            artifact_storage_factory=lambda: pytest.fail(
                "the patched verifier owns storage construction"
            ),
        )

    assert raised.value.quarantine is quarantine
    assert quarantine.poisoned is True
    assert quarantine.held_count == 1
    assert events == ["lease-held"]


def test_environment_limit_baseline_ignores_the_mutable_settings_singleton(
    monkeypatch,
) -> None:
    monkeypatch.setenv("WEBARCHIVER_SITE_AI_RUNTIME_MEMORY_BYTES", "777")
    mutated = Settings(_env_file=None, site_ai_runtime_memory_bytes=999)
    monkeypatch.setattr(dependencies, "get_settings", lambda: mutated)

    baseline = dependencies._environment_limit_baseline()

    assert baseline.runtime["memory_bytes"] == 777


def test_startup_overlay_runs_inside_the_first_execution_scope(monkeypatch) -> None:
    backend = InProcessGateBackend()
    quarantine = ExecutionGateQuarantine()
    observed: list[object] = []

    class Db:
        def __init__(self, *, execution_scope):
            assert execution_scope.can_execute

        def __enter__(self):
            scope = current_execution_scope()
            scope.assert_active()
            observed.append(scope)
            return self

        def __exit__(self, *_args):
            observed.append("session-closed")

    def apply(db, *, activate_restart_required):
        assert isinstance(db, Db)
        assert activate_restart_required is True
        current_execution_scope().assert_active()
        observed.append("overlay")

    monkeypatch.setattr(dependencies, "apply_runtime_overrides", apply)
    monkeypatch.setattr(
        dependencies,
        "clear_overlay_cache",
        lambda: observed.append("cache-cleared"),
    )

    dependencies._apply_startup_overlay(
        gate_backend=backend,  # type: ignore[arg-type]
        quarantine=quarantine,
        session_factory=Db,
    )

    assert observed[1:] == ["cache-cleared", "overlay", "session-closed"]
    assert quarantine.poisoned is False
    with dependencies.ExecutionGateController(
        backend,
        quarantine=quarantine,
    ).execution_scope() as scope:
        assert scope.can_execute is True


def test_startup_overlay_failure_is_value_free_and_releases_the_gate(
    monkeypatch,
) -> None:
    backend = InProcessGateBackend()
    quarantine = ExecutionGateQuarantine()
    secret = "postgresql://operator:never-print@example.invalid/project"

    class Db:
        def __init__(self, *, execution_scope):
            assert execution_scope.can_execute

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

    def fail(*_args, **_kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr(dependencies, "apply_runtime_overrides", fail)

    with pytest.raises(dependencies.ProductionRuntimeDependencyError) as raised:
        dependencies._apply_startup_overlay(
            gate_backend=backend,  # type: ignore[arg-type]
            quarantine=quarantine,
            session_factory=Db,
        )

    assert secret not in repr(raised.value)
    assert raised.value.__cause__ is None
    assert quarantine.poisoned is False
    with dependencies.ExecutionGateController(
        backend,
        quarantine=quarantine,
    ).execution_scope() as scope:
        assert scope.can_execute is True


def test_sqlalchemy_url_is_converted_without_exposing_it_on_error() -> None:
    converted = dependencies._postgres_conninfo(
        "postgresql+psycopg://worker:p%40ss@db.example/project?sslmode=require",
        label="data lane",
    )

    assert converted.startswith("postgresql://")
    assert "+psycopg" not in converted
    assert "sslmode=require" in converted
    assert conninfo_to_dict(converted)["password"] == "p@ss"

    secret = "secret-token"
    with pytest.raises(dependencies.ProductionRuntimeDependencyError) as raised:
        dependencies._postgres_conninfo(
            f"sqlite:///{secret}",
            label="data lane",
        )
    assert secret not in repr(raised.value)
    assert raised.value.__cause__ is None


def test_database_roles_must_target_the_same_database_without_leaking_urls() -> None:
    dependencies._require_same_database_target(
        application_url="postgresql+psycopg://app:a@db.example/project",
        control_url="postgresql://control:b@db.example/project",
        data_url="postgresql://data:c@db.example/project",
    )

    secret = "do-not-print"
    with pytest.raises(dependencies.ProductionRuntimeDependencyError) as raised:
        dependencies._require_same_database_target(
            application_url="postgresql://app:a@db.example/project",
            control_url="postgresql://control:b@db.example/project",
            data_url=f"postgresql://data:{secret}@other.example/project",
        )

    assert secret not in repr(raised.value)
    assert "other.example" not in repr(raised.value)


@pytest.mark.parametrize(
    "unsafe_url",
    (
        "postgresql://app:a@db1.example,db2.example/project",
        "postgresql://app:a@db.example/project?target_session_attrs=any",
        "postgresql://app:a@db.example/project?load_balance_hosts=random",
        "postgresql://app:a@db.example/project?service=cluster",
    ),
)
def test_database_target_rejects_ambiguous_or_non_primary_routing(
    unsafe_url: str,
) -> None:
    with pytest.raises(dependencies.ProductionRuntimeDependencyError):
        dependencies._database_target(unsafe_url)


def test_overlay_failure_precedes_every_setting_bound_constructor(
    monkeypatch,
) -> None:
    settings = Settings(
        _env_file=None,
        database_url=(
            "postgresql+psycopg://webarchiver:webarchiver@localhost/webarchiver"
        ),
        site_ai_data_database_url=(
            "postgresql://site_ai_data:data@localhost/webarchiver"
        ),
        site_ai_backend_control_database_url=(
            "postgresql://site_ai_control:control@localhost/webarchiver"
        ),
    )
    constructed: list[str] = []

    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    monkeypatch.setattr(
        dependencies,
        "_recover_startup_boundary",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        dependencies,
        "_apply_startup_overlay",
        lambda **_kwargs: (_ for _ in ()).throw(
            dependencies.ProductionRuntimeDependencyError("overlay unavailable")
        ),
    )
    monkeypatch.setattr(
        dependencies,
        "default_package_layout",
        lambda: constructed.append("layout"),
    )

    with pytest.raises(
        dependencies.ProductionRuntimeDependencyError,
        match="overlay unavailable",
    ):
        dependencies.build_production_runtime_dependencies()

    assert constructed == []


def test_builder_exports_a_poisoned_startup_boundary_without_error_values(
    monkeypatch,
) -> None:
    settings = Settings(
        _env_file=None,
        database_url=(
            "postgresql+psycopg://webarchiver:webarchiver@localhost/webarchiver"
        ),
        site_ai_data_database_url=(
            "postgresql://site_ai_data:data@localhost/webarchiver"
        ),
        site_ai_backend_control_database_url=(
            "postgresql://site_ai_control:control@localhost/webarchiver"
        ),
    )
    captured: dict[str, ExecutionGateQuarantine] = {}
    secret = "postgresql://operator:never-print@example.invalid/project"

    def fail(**kwargs):
        quarantine = kwargs["quarantine"]
        assert isinstance(quarantine, ExecutionGateQuarantine)
        captured["quarantine"] = quarantine
        quarantine.poison(ConnectionError(secret))
        raise RuntimeError(secret)

    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    monkeypatch.setattr(
        dependencies,
        "_recover_startup_boundary",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(dependencies, "_build_guarded_dependencies", fail)

    with pytest.raises(dependencies.ProductionRuntimeQuarantined) as raised:
        dependencies.build_production_runtime_dependencies()

    assert raised.value.quarantine is captured["quarantine"]
    assert raised.value.__cause__ is None
    assert raised.value.quarantine.poisoned is True
    assert secret not in repr(raised.value)


@pytest.mark.parametrize(
    "apex_domain_id",
    (-(1 << 31), -1, 0, (1 << 31) - 1),
)
def test_execution_preflight_uses_the_real_transaction_boundary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    apex_domain_id: int,
) -> None:
    events: list[str] = []
    contract = object()
    source = tmp_path / "package-zero"

    class Scope:
        can_execute = True

        def __enter__(self):
            events.append("global-enter")
            return self

        def __exit__(self, *_args):
            events.append("global-exit")

        def assert_active(self):
            assert current_execution_scope() is self
            events.append("assert")

        def quarantine(self, _cause=None):
            events.append("quarantine")

    class Transaction:
        def __enter__(self):
            events.append("transaction-enter")
            return self

        def __exit__(self, *_args):
            events.append("transaction-rollback-and-close")

    execution = SimpleNamespace(
        execution_scope=lambda: Scope(),
        gate_backend=object(),
        quarantine=object(),
        validation_transaction_scope=object(),
        context_factory=object(),
        supervisor=object(),
        runtime_transaction_scope=lambda limits, package_id: (
            package_id == 0 and events.append("runtime-package:0") or None
        )
        or (events.append(("limits", limits)) or Transaction()),
        runtime_resolver=lambda package_id: (
            current_execution_scope().assert_active()
            or events.append(f"resolve:{package_id}")
            or SimpleNamespace(
                contract=contract,
                runtime=SimpleNamespace(source=source),
            )
        ),
    )
    runtime_limits = {"wall_seconds": 1.0}

    def limits():
        current_execution_scope().assert_active()
        events.append("limits-read")
        return SimpleNamespace(runtime=runtime_limits)

    def validate(resolved, **kwargs):
        assert resolved is contract
        assert kwargs == {
            "source": source,
            "apex_domain_id": apex_domain_id,
            "gate_backend": execution.gate_backend,
            "quarantine": execution.quarantine,
            "fence_check": kwargs["fence_check"],
            "transaction_scope": execution.validation_transaction_scope,
            "context_factory": execution.context_factory,
            "supervisor": execution.supervisor,
        }
        assert callable(kwargs["fence_check"])
        events.append("lifecycle")

    monkeypatch.setattr(dependencies, "validate_lifecycle", validate)

    dependencies._preflight_execution_boundary(execution, limits, apex_domain_id)

    assert events == [
        "global-enter",
        "assert",
        "assert",
        "limits-read",
        "runtime-package:0",
        ("limits", runtime_limits),
        "transaction-enter",
        "assert",
        "transaction-rollback-and-close",
        "assert",
        "resolve:0",
        "assert",
        "global-exit",
        "lifecycle",
    ]


def test_execution_preflight_without_an_apex_proves_only_the_unbound_boundary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    execution = _stub_preflight_execution(tmp_path)
    monkeypatch.setattr(
        dependencies,
        "validate_lifecycle",
        lambda *_args, **_kwargs: pytest.fail(
            "an apex-free database cannot enter the production helper lifecycle"
        ),
    )

    dependencies._preflight_execution_boundary(
        execution,
        lambda: SimpleNamespace(runtime={"wall_seconds": 1.0}),
        None,
    )

    assert execution.preflight_events == [
        "execution-enter",
        "runtime-transaction",
        "runtime-resolver",
        "execution-exit",
    ]


@pytest.mark.parametrize(
    "apex_domain_id",
    (False, -(1 << 31) - 1, 1 << 31, 1.0, "1"),
)
def test_execution_preflight_rejects_a_fabricated_apex_before_side_effects(
    tmp_path: Path,
    apex_domain_id: object,
) -> None:
    execution = _stub_preflight_execution(tmp_path)

    with pytest.raises(
        dependencies.ProductionRuntimeDependencyError,
        match=r"requires an active apex$",
    ):
        dependencies._preflight_execution_boundary(
            execution,
            lambda: SimpleNamespace(runtime={"wall_seconds": 1.0}),
            apex_domain_id,  # type: ignore[arg-type]
        )

    assert execution.preflight_events == []


def _stub_preflight_execution(
    tmp_path: Path,
    *,
    quarantine: ExecutionGateQuarantine | None = None,
) -> SimpleNamespace:
    events: list[str] = []

    class Scope:
        can_execute = True

        def __enter__(self):
            events.append("execution-enter")
            return self

        def __exit__(self, *_args):
            events.append("execution-exit")
            return None

        def assert_active(self):
            return None

    snapshot = SimpleNamespace(
        contract=object(),
        runtime=SimpleNamespace(source=tmp_path / "package-zero"),
    )

    def transaction_scope(_limits, _package_id):
        events.append("runtime-transaction")
        return nullcontext()

    def resolve(_package_id):
        events.append("runtime-resolver")
        return snapshot

    return SimpleNamespace(
        preflight_events=events,
        execution_scope=lambda: Scope(),
        gate_backend=object(),
        quarantine=(
            quarantine if quarantine is not None else ExecutionGateQuarantine()
        ),
        validation_transaction_scope=object(),
        context_factory=object(),
        supervisor=object(),
        runtime_transaction_scope=transaction_scope,
        runtime_resolver=resolve,
    )


@pytest.mark.parametrize(
    ("selected", "expected"),
    (
        (-(1 << 31), -(1 << 31)),
        (-1, -1),
        (0, 0),
        ((1 << 31) - 1, (1 << 31) - 1),
        (None, None),
    ),
)
def test_preflight_apex_selection_is_gate_bound_and_allows_an_empty_database(
    selected: int | None,
    expected: int | None,
) -> None:
    backend = InProcessGateBackend()
    quarantine = ExecutionGateQuarantine()
    events: list[str] = []

    class Result:
        def scalar_one_or_none(self):
            events.append("scalar")
            return selected

    class Db:
        def __init__(self, *, execution_scope):
            execution_scope.assert_active()
            events.append("session-created")

        def __enter__(self):
            events.append("session-enter")
            return self

        def execute(self, statement):
            current_execution_scope().assert_active()
            rendered = str(statement.compile(compile_kwargs={"literal_binds": True}))
            assert "is_deleted" not in rendered
            assert "ORDER BY apex_domains.id" in rendered
            assert "LIMIT 1" in rendered
            events.append("query")
            return Result()

        def __exit__(self, *_args):
            events.append("session-exit")

    assert (
        dependencies._preflight_apex_domain_id(
            gate_backend=backend,  # type: ignore[arg-type]
            quarantine=quarantine,
            session_factory=Db,
        )
        == expected
    )
    assert events == [
        "session-created",
        "session-enter",
        "query",
        "scalar",
        "session-exit",
    ]
    assert quarantine.poisoned is False


def test_execution_preflight_retries_one_clean_startup_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    execution = _stub_preflight_execution(tmp_path)
    calls: list[tuple[object, dict[str, object]]] = []
    limit_calls = 0

    def validate(contract, **kwargs):
        calls.append((contract, kwargs))
        if len(calls) == 1:
            raise InvocationStartupUnavailable("transient startup failure")

    monkeypatch.setattr(dependencies, "validate_lifecycle", validate)

    def limits():
        nonlocal limit_calls
        limit_calls += 1
        return SimpleNamespace(runtime={"wall_seconds": 1.0})

    dependencies._preflight_execution_boundary(
        execution,
        limits,
        23,
    )

    assert len(calls) == 2
    assert limit_calls == 1
    assert execution.preflight_events == [
        "execution-enter",
        "runtime-transaction",
        "runtime-resolver",
        "execution-exit",
    ]
    assert calls[0][0] is calls[1][0]
    assert calls[0][1]["source"] == calls[1][1]["source"]
    assert calls[0][1]["gate_backend"] is calls[1][1]["gate_backend"]
    assert calls[0][1]["quarantine"] is calls[1][1]["quarantine"]
    assert execution.quarantine.poisoned is False


def test_execution_preflight_stops_after_two_startup_failures(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    execution = _stub_preflight_execution(tmp_path)
    calls = 0
    secret = "launcher-secret"

    def validate(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise InvocationStartupUnavailable(secret)

    monkeypatch.setattr(dependencies, "validate_lifecycle", validate)

    with pytest.raises(
        dependencies.ProductionRuntimeDependencyError,
        match=r"^Site-AI execution boundary preflight failed$",
    ) as raised:
        dependencies._preflight_execution_boundary(
            execution,
            lambda: SimpleNamespace(runtime={"wall_seconds": 1.0}),
            23,
        )

    assert calls == 2
    assert raised.value.__cause__ is None
    assert secret not in repr(raised.value)


def test_execution_preflight_does_not_retry_a_poisoned_boundary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    quarantine = ExecutionGateQuarantine()
    execution = _stub_preflight_execution(tmp_path, quarantine=quarantine)
    calls = 0

    def validate(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        quarantine.poison(RuntimeError("cleanup was not proved"))
        raise InvocationStartupUnavailable("startup failed")

    monkeypatch.setattr(dependencies, "validate_lifecycle", validate)

    with pytest.raises(
        dependencies.ProductionRuntimeDependencyError,
        match=r"^Site-AI execution boundary preflight failed$",
    ):
        dependencies._preflight_execution_boundary(
            execution,
            lambda: SimpleNamespace(runtime={"wall_seconds": 1.0}),
            23,
        )

    assert calls == 1
    assert quarantine.poisoned is True


@pytest.mark.parametrize(
    "failure_factory",
    [
        pytest.param(
            lambda: ExceptionGroup(
                "startup and cleanup failed",
                [
                    InvocationStartupUnavailable("startup failed"),
                    RuntimeError("cleanup failed"),
                ],
            ),
            id="grouped-cleanup-failure",
        ),
        pytest.param(
            lambda: IsolationUnavailable("isolation unavailable"),
            id="isolation-unavailable",
        ),
        pytest.param(
            lambda: InvocationFailed("package failed"),
            id="invocation-failed",
        ),
    ],
)
def test_execution_preflight_does_not_retry_other_failures(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    failure_factory: Callable[[], BaseException],
) -> None:
    execution = _stub_preflight_execution(tmp_path)
    calls = 0

    def validate(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise failure_factory()

    monkeypatch.setattr(dependencies, "validate_lifecycle", validate)

    with pytest.raises(
        dependencies.ProductionRuntimeDependencyError,
        match=r"^Site-AI execution boundary preflight failed$",
    ):
        dependencies._preflight_execution_boundary(
            execution,
            lambda: SimpleNamespace(runtime={"wall_seconds": 1.0}),
            23,
        )

    assert calls == 1


def test_execution_preflight_does_not_retry_a_startup_failure_subclass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class SpecializedStartupFailure(InvocationStartupUnavailable):
        pass

    execution = _stub_preflight_execution(tmp_path)
    calls = 0

    def validate(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise SpecializedStartupFailure("specialized startup failure")

    monkeypatch.setattr(dependencies, "validate_lifecycle", validate)

    with pytest.raises(dependencies.ProductionRuntimeDependencyError):
        dependencies._preflight_execution_boundary(
            execution,
            lambda: SimpleNamespace(runtime={"wall_seconds": 1.0}),
            23,
        )

    assert calls == 1


def test_execution_preflight_does_not_retry_the_second_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    execution = _stub_preflight_execution(tmp_path)
    failures = iter(
        (
            InvocationStartupUnavailable("transient startup failure"),
            IsolationUnavailable("isolation unavailable"),
        )
    )
    calls = 0

    def validate(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise next(failures)

    monkeypatch.setattr(dependencies, "validate_lifecycle", validate)

    with pytest.raises(
        dependencies.ProductionRuntimeDependencyError,
        match=r"^Site-AI execution boundary preflight failed$",
    ):
        dependencies._preflight_execution_boundary(
            execution,
            lambda: SimpleNamespace(runtime={"wall_seconds": 1.0}),
            23,
        )

    assert calls == 2


def test_execution_preflight_rejects_package_zero_python_cache_without_deleting_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []
    source = tmp_path / "package-zero"
    cache = source / "__pycache__"
    cache.mkdir(parents=True)
    marker = cache / "router.cpython-313.pyc"
    marker.write_bytes(b"generated")

    class Scope:
        can_execute = True

        def __enter__(self):
            events.append("global-enter")
            return self

        def __exit__(self, *_args):
            events.append("global-exit")

        def assert_active(self):
            assert current_execution_scope() is self
            events.append("assert")

        def quarantine(self, _cause=None):
            events.append("quarantine")

    class Transaction:
        def __enter__(self):
            events.append("transaction-enter")
            return self

        def __exit__(self, *_args):
            events.append("transaction-rollback-and-close")

    def resolve(package_id: int):
        assert package_id == 0
        current_execution_scope().assert_active()
        events.append("resolve:0")
        return PackageTree.capture(source)

    execution = SimpleNamespace(
        execution_scope=lambda: Scope(),
        runtime_transaction_scope=lambda _limits, package_id: (
            package_id == 0 and events.append("runtime-package:0") or None
        )
        or Transaction(),
        runtime_resolver=resolve,
    )
    monkeypatch.setattr(
        dependencies,
        "validate_lifecycle",
        lambda *_args, **_kwargs: events.append("lifecycle"),
    )

    with pytest.raises(
        dependencies.ProductionRuntimeDependencyError,
        match=r"^Site-AI execution boundary preflight failed$",
    ) as raised:
        dependencies._preflight_execution_boundary(
            execution,
            lambda: SimpleNamespace(runtime={"wall_seconds": 1.0}),
            23,
        )

    nested = raised.value.__context__
    assert isinstance(nested, PackageTreeError)
    assert str(nested) == ("generated cache directory is not accepted: __pycache__")
    assert raised.value.__cause__ is None
    assert marker.read_bytes() == b"generated"
    assert events == [
        "global-enter",
        "assert",
        "runtime-package:0",
        "transaction-enter",
        "assert",
        "transaction-rollback-and-close",
        "assert",
        "resolve:0",
        "global-exit",
    ]


def test_execution_preflight_reports_the_invalid_runtime_setting_key() -> None:
    class Scope:
        can_execute = True

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def assert_active(self):
            assert current_execution_scope() is self

        def quarantine(self, _cause=None):
            raise AssertionError("configuration failure must not quarantine")

    execution = SimpleNamespace(
        execution_scope=lambda: Scope(),
        runtime_transaction_scope=lambda _limits, _package_id: (_ for _ in ()).throw(
            AssertionError("invalid limits must stop before the broker")
        ),
        runtime_resolver=lambda _package_id: (_ for _ in ()).throw(
            AssertionError("invalid limits must stop before snapshot resolution")
        ),
    )
    key = "site_ai_runtime_memory_bytes"

    with pytest.raises(
        dependencies.ProductionRuntimeLimitsInvalid,
        match=key,
    ) as raised:
        dependencies._preflight_execution_boundary(
            execution,
            lambda: (_ for _ in ()).throw(
                RuntimeLimitSettingError(
                    f"runtime setting {key} must be a positive integer"
                )
            ),
            23,
        )

    assert raised.value.__cause__ is None


def test_builder_reuses_one_gate_quarantine_and_store_graph(
    monkeypatch,
    tmp_path: Path,
) -> None:
    settings = Settings(
        _env_file=None,
        database_url=(
            "postgresql+psycopg://webarchiver:webarchiver@localhost/webarchiver"
        ),
        site_ai_package_store_root=str(tmp_path / "store"),
        site_ai_agent_run_root=str(tmp_path / "agents"),
        site_ai_invocation_state_root=str(tmp_path / "invocations"),
        site_ai_delegated_cgroup_root=str(tmp_path / "cgroup"),
        site_ai_data_database_url=(
            "postgresql://site_ai_data:data@localhost/webarchiver"
        ),
        site_ai_backend_control_database_url=(
            "postgresql://site_ai_control:control@localhost/webarchiver"
        ),
    )
    events: list[str] = []

    class Layout:
        candidates = tmp_path / "store" / "candidates"

        def ensure_directories(self):
            events.append("layout")

    layout = Layout()
    repository = SimpleNamespace(layout=layout)
    releases = SimpleNamespace(repository=repository)
    candidates = SimpleNamespace(root=layout.candidates)
    isolation = SimpleNamespace(
        delegated_cgroup_root=tmp_path / "cgroup",
        bubblewrap=Path("/usr/bin/bwrap"),
        cleanup_seconds=1.0,
    )
    execution = SimpleNamespace(
        runtime_resolver=lambda package_id: events.append(f"resolve:{package_id}"),
    )
    captured: dict[str, object] = {}

    monkeypatch.setattr(dependencies, "get_settings", lambda: settings)
    monkeypatch.setattr(
        dependencies,
        "_runtime_http_proxy_url",
        lambda current: (
            None
            if current is settings
            else pytest.fail("proxy lookup must use the constructed settings")
        ),
    )
    monkeypatch.setattr(
        dependencies,
        "_recover_startup_boundary",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        dependencies,
        "_apply_startup_overlay",
        lambda **kwargs: events.append("overlay") or captured.update(kwargs),
    )
    monkeypatch.setattr(dependencies, "default_package_layout", lambda: layout)
    monkeypatch.setattr(
        dependencies,
        "PackageRepository",
        lambda value: events.append("repository") or repository,
    )
    repository.ensure = lambda: events.append("git")
    monkeypatch.setattr(
        dependencies,
        "PackageReleaseStore",
        lambda value, repo: releases,
    )
    monkeypatch.setattr(
        dependencies,
        "CandidateStore",
        lambda root: candidates,
    )
    candidates.ensure = lambda: events.append("candidates")
    monkeypatch.setattr(dependencies, "_isolation", lambda _settings: isolation)
    monkeypatch.setattr(
        dependencies,
        "PlaywrightBrowserFactory",
        lambda *, bubblewrap, cleanup_seconds: (
            "browser",
            bubblewrap,
            cleanup_seconds,
        ),
    )
    monkeypatch.setattr(
        dependencies,
        "CgroupHttpTransportFactory",
        lambda *, cleanup_seconds, proxy_url: (
            "http",
            cleanup_seconds,
            proxy_url,
        ),
    )
    monkeypatch.setattr(
        dependencies,
        "ProductionHelperFactory",
        lambda **kwargs: lambda *_args: kwargs,
    )

    def build_execution(**kwargs):
        captured["execution"] = kwargs
        return execution

    monkeypatch.setattr(
        dependencies,
        "build_production_package_execution",
        build_execution,
    )
    monkeypatch.setattr(
        dependencies,
        "_preflight_execution_boundary",
        lambda built, limits, apex_domain_id: (
            captured.update(preflight_apex_domain_id=apex_domain_id)
            or events.append("preflight")
        ),
    )
    monkeypatch.setattr(
        dependencies,
        "_preflight_apex_domain_id",
        lambda **kwargs: (captured.update(preflight_apex_query=kwargs) or 19),
    )

    result = dependencies.build_production_runtime_dependencies()

    execution_args = captured["execution"]
    assert execution_args["gate_backend"] is captured["gate_backend"]
    assert execution_args["quarantine"] is captured["quarantine"]
    assert execution_args["releases"] is releases
    assert execution_args["global_limits"] is result["global_limits"]
    assert isinstance(
        result["global_limits"],
        dependencies.DatabaseLifecycleLimitsProvider,
    )
    assert result["execution"] is execution
    assert result["repository"] is repository
    assert result["releases"] is releases
    assert result["candidates"] is candidates
    assert captured["preflight_apex_domain_id"] == 19
    assert captured["preflight_apex_query"] == {
        "gate_backend": captured["gate_backend"],
        "quarantine": captured["quarantine"],
        "session_factory": dependencies.SessionLocal,
    }
    assert "authoring_database_url" not in result
    assert events == [
        "overlay",
        "layout",
        "repository",
        "git",
        "candidates",
        "preflight",
    ]


def test_startup_resource_recovery_accepts_only_managed_durable_ids(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state"
    cgroup_root = tmp_path / "cgroup"
    state_root.mkdir()
    cgroup_root.mkdir()
    monkeypatch.setattr(
        dependencies,
        "settle_all_authoring_cgroups",
        lambda _root, *, deadline: 0,
    )
    managed = state_root / ("a" * 32)
    managed.mkdir()

    class Cursor:
        def execute(self, statement, parameters):
            assert "pg_stat_activity" in statement or "set_config" in statement

        def fetchall(self):
            return []

        def close(self):
            return None

    class Connection:
        autocommit = False

        def cursor(self):
            return Cursor()

        def close(self):
            return None

    isolation = SimpleNamespace(
        invocation_state_root=state_root,
        delegated_cgroup_root=cgroup_root,
    )
    recovered = dependencies._recover_startup_resources(
        isolation,
        control_connect=Connection,
        data_role="site_ai_data",
        deadline=dependencies.time.monotonic() + 1,
    )
    assert recovered == (managed,)

    unknown = state_root / "not-a-managed-id"
    unknown.mkdir()
    with pytest.raises(
        dependencies.ProductionRuntimeDependencyError,
        match="unknown durable identity",
    ):
        dependencies._recover_startup_resources(
            isolation,
            control_connect=Connection,
            data_role="site_ai_data",
            deadline=dependencies.time.monotonic() + 1,
        )


def test_startup_resource_recovery_settles_authoring_before_runtime_groups(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state"
    cgroup_root = tmp_path / "cgroup"
    state_root.mkdir()
    cgroup_root.mkdir()
    authoring = cgroup_root / f"authoring-p7-{'a' * 32}"
    authoring.mkdir()
    observed: list[tuple[Path, float]] = []

    class Cursor:
        def execute(self, _statement, _parameters):
            return None

        def fetchall(self):
            return []

        def close(self):
            return None

    class Connection:
        autocommit = False

        def cursor(self):
            return Cursor()

        def close(self):
            return None

    def settle(root: Path, *, deadline: float) -> int:
        observed.append((root, deadline))
        authoring.rmdir()
        return 1

    monkeypatch.setattr(dependencies, "settle_all_authoring_cgroups", settle)
    isolation = SimpleNamespace(
        invocation_state_root=state_root,
        delegated_cgroup_root=cgroup_root,
    )

    assert dependencies._recover_startup_resources(
        isolation,
        control_connect=Connection,
        data_role="site_ai_data",
        deadline=dependencies.time.monotonic() + 1,
    ) == ()
    assert observed and observed[0][0] == cgroup_root


@pytest.mark.parametrize("entry_kind", ("dangling", "regular"))
def test_startup_resource_recovery_rejects_unknown_cgroup_entries(
    tmp_path: Path,
    entry_kind: str,
) -> None:
    state_root = tmp_path / "state"
    cgroup_root = tmp_path / "cgroup"
    state_root.mkdir()
    cgroup_root.mkdir()
    entry = cgroup_root / "unknown-entry"
    if entry_kind == "dangling":
        entry.symlink_to(cgroup_root / "absent", target_is_directory=True)
    else:
        entry.write_text("not a cgroup control", encoding="utf-8")
    isolation = SimpleNamespace(
        invocation_state_root=state_root,
        delegated_cgroup_root=cgroup_root,
    )

    with pytest.raises(
        dependencies.ProductionRuntimeDependencyError,
        match="unknown durable identity",
    ):
        dependencies._recover_startup_resources(
            isolation,
            control_connect=lambda: None,
            data_role="site_ai_data",
            deadline=dependencies.time.monotonic() + 1,
        )


def test_startup_backend_recovery_uses_immutable_pid_start_identity() -> None:
    calls: list[tuple[str, object]] = []

    class Cursor:
        scans = 0
        rows: list[tuple[object, ...]] = []

        def execute(self, statement, parameters):
            calls.append((statement, parameters))
            if "SELECT pid, backend_start" in statement:
                self.scans += 1
                self.rows = [(42, "backend-start")] if self.scans == 1 else []
            elif "pg_terminate_backend" in statement:
                self.rows = [(True,)]
            else:
                self.rows = []

        def fetchall(self):
            return list(self.rows)

        def close(self):
            return None

    cursor = Cursor()

    class Connection:
        autocommit = False

        def cursor(self):
            return cursor

        def close(self):
            return None

    dependencies._terminate_data_backends(
        Connection,
        data_role="site_ai_data",
        deadline=dependencies.time.monotonic() + 1,
    )

    terminate = next(
        (statement, parameters)
        for statement, parameters in calls
        if "pg_terminate_backend" in statement
    )
    assert "backend_start = %s" in terminate[0]
    assert terminate[1] == (42, "backend-start", "site_ai_data")
