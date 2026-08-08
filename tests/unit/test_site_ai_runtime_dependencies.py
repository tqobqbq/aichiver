from __future__ import annotations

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
from webarchiver.site_ai.runtime_limits import RuntimeLimitSettingError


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


def test_execution_preflight_uses_the_real_transaction_boundary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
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
            package_id == 0
            and events.append("runtime-package:0")
            or None
        ) or (
            events.append(("limits", limits)) or Transaction()
        ),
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

    dependencies._preflight_execution_boundary(execution, limits)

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
        )

    assert raised.value.__cause__ is None


def test_builder_reuses_one_gate_quarantine_and_store_graph(
    monkeypatch,
    tmp_path: Path,
) -> None:
    settings = Settings(
        _env_file=None,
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
        lambda built, limits: events.append("preflight"),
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
) -> None:
    state_root = tmp_path / "state"
    cgroup_root = tmp_path / "cgroup"
    state_root.mkdir()
    cgroup_root.mkdir()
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
