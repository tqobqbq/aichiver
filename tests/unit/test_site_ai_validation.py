from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from webarchiver.route_packages.execution_context import ExecutionFence
from webarchiver.route_packages.gates import (
    GLOBAL_EXECUTION_GATE,
    ExecutionGateQuarantine,
    GateKey,
    GateMode,
)
from webarchiver.site_ai.db_broker import (
    BackendTerminationUnknown,
    CommitOutcomeUnknown,
    PlatformResult,
)
from webarchiver.site_ai.lifecycle_contract import (
    LifecycleContractError,
    LifecycleLoadError,
    LoadedPackage,
    PackageContract,
    ResolvedPackageContract,
    load_package_contract,
    parse_package_contract,
    validate_package_contract,
)
from webarchiver.site_ai.lifecycle_executor import (
    AcceptedPrepareFailed,
    ActivationCommitOutcomeUnknown,
    InvocationContext,
    ValidationGateUnavailable,
    ValidationTargetEvidenceMissing,
    _probe_registered_plan_routes,
    execute_accepted_prepare,
    invocation_trace_from_failure,
    validate_lifecycle,
)
from webarchiver.site_ai.limits import (
    LimitConfigurationError,
    global_lifecycle_limits,
    resolve_effective_limits,
)
from webarchiver.site_ai.package_tree import PackageTree
from webarchiver.settings import Settings

GLOBAL_LIMITS = {
    "validation": {
        "wall_seconds": 30.0,
        "memory_bytes": 256 * 1024 * 1024,
        "pids": 32,
        "scratch_bytes": 64 * 1024 * 1024,
    },
    "runtime": {
        "wall_seconds": 10.0,
        "memory_bytes": 128 * 1024 * 1024,
        "pids": 16,
        "scratch_bytes": 32 * 1024 * 1024,
    },
}


def test_invocation_trace_is_recovered_from_nested_validation_failure() -> None:
    cause = RuntimeError("timeout: HTTP helper timed out")
    cause.site_ai_invocation_trace = (  # type: ignore[attr-defined]
        {
            "phase": "trial",
            "call_index": 2,
            "method": "http.get",
            "target_sha256": "a" * 64,
            "result": "timeout",
        },
    )
    wrapper = RuntimeError("validation failed")
    wrapper.__cause__ = cause

    assert invocation_trace_from_failure(wrapper) == (
        {
            "phase": "trial",
            "call_index": 2,
            "method": "http.get",
            "target_sha256": "a" * 64,
            "target_class": None,
            "route_id": None,
            "requested_timeout_seconds": None,
            "effective_timeout_seconds": None,
            "started_ms": None,
            "finished_ms": None,
            "elapsed_ms": None,
            "result": "timeout",
            "error_kind": None,
            "http_status": None,
            "content_type": None,
            "body_bytes": None,
        },
    )


def test_invocation_trace_sanitizes_forged_rows_and_caps_count() -> None:
    failure = RuntimeError("validation failed")
    failure.site_ai_invocation_trace = tuple(  # type: ignore[attr-defined]
        {
            "phase": "trial",
            "call_index": index,
            "method": "http.get",
            "target_sha256": "z" * 64,
            "route_id": "pool:https://secret.example",
            "content_type": "https://secret.example/path",
            "result": "timeout",
            "body_bytes": 10**30,
            "raw_url": "https://secret.example/path",
        }
        for index in range(70)
    )

    trace = invocation_trace_from_failure(failure)

    assert len(trace) == 64
    assert set(trace[0]) == {
        "phase",
        "call_index",
        "method",
        "target_sha256",
        "target_class",
        "route_id",
        "requested_timeout_seconds",
        "effective_timeout_seconds",
        "started_ms",
        "finished_ms",
        "elapsed_ms",
        "result",
        "error_kind",
        "http_status",
        "content_type",
        "body_bytes",
    }
    assert trace[0]["target_sha256"] is None
    assert trace[0]["route_id"] is None
    assert trace[0]["content_type"] is None
    assert trace[0]["body_bytes"] is None
    assert "raw_url" not in trace[0]


def test_invocation_trace_discards_mapping_rows_that_raise_without_masking_failure() -> None:
    class ExplodingMapping(Mapping[str, object]):
        calls = 0

        def __getitem__(self, _key: str) -> object:
            type(self).calls += 1
            raise KeyboardInterrupt("forged diagnostic mapping")

        def __iter__(self) -> Iterator[str]:
            return iter(())

        def __len__(self) -> int:
            return 0

        def get(self, _key: str, _default: object = None) -> object:
            type(self).calls += 1
            raise KeyboardInterrupt("forged diagnostic mapping")

    failure = RuntimeError("original validation failure")
    failure.site_ai_invocation_trace = (  # type: ignore[attr-defined]
        ExplodingMapping(),
        {
            "phase": "trial",
            "call_index": 7,
            "method": "http.get",
            "result": "ok",
        },
    )

    assert invocation_trace_from_failure(failure) == (
        {
            "phase": "trial",
            "call_index": 7,
            "method": "http.get",
            "target_sha256": None,
            "target_class": None,
            "route_id": None,
            "requested_timeout_seconds": None,
            "effective_timeout_seconds": None,
            "started_ms": None,
            "finished_ms": None,
            "elapsed_ms": None,
            "result": "ok",
            "error_kind": None,
            "http_status": None,
            "content_type": None,
            "body_bytes": None,
        },
    )
    assert ExplodingMapping.calls == 0


def test_invocation_trace_rejects_container_subclasses_before_slicing() -> None:
    class ExpandingList(list[object]):
        calls = 0

        def __getitem__(self, key: object) -> object:
            type(self).calls += 1
            if isinstance(key, slice):
                return list(super().__getitem__(key)) * 100
            return super().__getitem__(key)  # type: ignore[index]

    failure = RuntimeError("original validation failure")
    failure.site_ai_invocation_trace = ExpandingList(  # type: ignore[attr-defined]
        [
            {
                "phase": "trial",
                "call_index": 1,
                "method": "http.get",
                "result": "ok",
            }
        ]
    )

    assert invocation_trace_from_failure(failure) == ()
    assert ExpandingList.calls == 0


def test_invocation_trace_hostile_exception_edges_do_not_mask_trace() -> None:
    class HostileFailure(RuntimeError):
        def __getattribute__(self, name: str) -> object:
            if name in {"__cause__", "__context__", "exceptions"}:
                raise KeyboardInterrupt("forged exception edge")
            return super().__getattribute__(name)

    failure = HostileFailure("original validation failure")
    failure.site_ai_invocation_trace = (  # type: ignore[attr-defined]
        {
            "phase": "trial",
            "call_index": 3,
            "method": "http.get",
            "result": "timeout",
        },
    )

    trace = invocation_trace_from_failure(failure)

    assert len(trace) == 1
    assert trace[0]["call_index"] == 3
    assert trace[0]["result"] == "timeout"


ROUTER = """\
def run(ctx, request):
    raise AssertionError("validation must not call router.run")
"""


LIFECYCLE = """\
LIMITS = {
    "validation": {"wall_seconds": 90.0},
    "runtime": {},
}

def prepare(ctx):
    pass

def trial(ctx):
    pass
"""


def _package(
    root: Path,
    *,
    router: str = ROUTER,
    lifecycle: str = LIFECYCLE,
    extra: Mapping[str, str | bytes] | None = None,
) -> Path:
    root.mkdir(parents=True)
    (root / "router.py").write_text(router, encoding="utf-8")
    (root / "lifecycle.py").write_text(lifecycle, encoding="utf-8")
    for relative, content in (extra or {}).items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
    return root


def test_static_contract_uses_one_immutable_tree_without_executing_top_level(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "imported"
    lifecycle = f"""\
from pathlib import Path
Path({str(marker)!r}).write_text("executed", encoding="utf-8")

LIMITS = {{"validation": {{}}, "runtime": {{}}}}

def prepare(ctx):
    pass

def trial(ctx):
    pass
"""
    root = _package(
        tmp_path / "candidate",
        lifecycle=lifecycle,
        extra={
            "parsers/forum.py": "def parse(value):\n    return value\n",
            "templates/topic.codec.html": "<article></article>\n",
            "anything.bin": b"\x00\x01",
        },
    )

    tree = PackageTree.capture(root)
    package = parse_package_contract(tree)

    assert package.tree is tree
    assert package.digest == tree.digest
    assert package.python_files == (
        "lifecycle.py",
        "parsers/forum.py",
        "router.py",
    )
    assert not marker.exists()


def test_static_contract_rejects_sqlalchemy_named_placeholders(
    tmp_path: Path,
) -> None:
    root = _package(
        tmp_path / "package",
        extra={
            "storage.py": """\
def save(ctx, value):
    ctx.db.execute(
        "INSERT INTO items(value) VALUES (:value)",
        {"value": value},
    )
""",
        },
    )

    with pytest.raises(
        LifecycleContractError,
        match="ctx.db literal SQL is invalid",
    ):
        validate_package_contract(root, global_limits=GLOBAL_LIMITS)


@pytest.mark.parametrize(
    ("statement", "parameters"),
    (
        ("SELECT %s::text", "[value]"),
        ("SELECT %(value)s::text", '{"value": value}'),
    ),
)
def test_static_contract_accepts_psycopg_literal_placeholders(
    tmp_path: Path,
    statement: str,
    parameters: str,
) -> None:
    root = _package(
        tmp_path / "package",
        extra={
            "storage.py": (
                "def load(ctx, value):\n"
                f"    return ctx.db.scalar({statement!r}, {parameters})\n"
            ),
        },
    )

    validate_package_contract(root, global_limits=GLOBAL_LIMITS)


@pytest.mark.parametrize(
    ("filename", "source", "message"),
    [
        (
            "lifecycle.py",
            "LIMITS = {'validation': {}, 'runtime': {}}\n"
            "async def prepare(ctx): pass\n"
            "def trial(ctx): pass\n",
            "must be synchronous",
        ),
        (
            "lifecycle.py",
            "LIMITS = {'validation': {}, 'runtime': {}}\n"
            "def prepare(ctx): pass\n"
            "def trial(ctx, request=None): pass\n",
            "must have signature",
        ),
        (
            "router.py",
            "def decorate(fn): return fn\n"
            "@decorate\n"
            "def run(ctx, request): pass\n",
            "must not be decorated",
        ),
        (
            "lifecycle.py",
            "LIMITS = {'validation': {}, 'runtime': {}}\n"
            "def prepare(ctx): pass\n"
            "prepare = lambda ctx: None\n"
            "def trial(ctx): pass\n",
            "must not be rebound",
        ),
        (
            "lifecycle.py",
            "def limits(): return {'validation': {}, 'runtime': {}}\n"
            "LIMITS = limits()\n"
            "def prepare(ctx): pass\n"
            "def trial(ctx): pass\n",
            "literal mapping",
        ),
    ],
)
def test_static_contract_rejects_non_contract_entrypoints(
    tmp_path: Path,
    filename: str,
    source: str,
    message: str,
) -> None:
    root = _package(tmp_path / "candidate")
    (root / filename).write_text(source, encoding="utf-8")

    with pytest.raises(LifecycleContractError, match=message):
        parse_package_contract(PackageTree.capture(root))


def test_static_contract_compiles_every_python_file(tmp_path: Path) -> None:
    root = _package(
        tmp_path / "candidate",
        extra={"arbitrary_name.py": "def broken(:\n    pass\n"},
    )

    with pytest.raises(LifecycleContractError, match="arbitrary_name.py"):
        parse_package_contract(PackageTree.capture(root))


def test_fixed_files_are_required_but_no_other_filename_is_special(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path / "candidate")
    (root / "router.py").unlink()

    with pytest.raises(LifecycleContractError, match="router.py"):
        parse_package_contract(PackageTree.capture(root))


def test_limits_merge_per_phase_and_have_no_global_hard_max() -> None:
    enormous = 10**1000
    effective = resolve_effective_limits(
        GLOBAL_LIMITS,
        {
            "validation": {"memory_bytes": enormous},
            "runtime": {"wall_seconds": 1.5},
        },
    )

    assert effective.validation["memory_bytes"] == enormous
    assert effective.validation["wall_seconds"] == 30.0
    assert effective.runtime["wall_seconds"] == 1.5
    assert effective.runtime["memory_bytes"] == GLOBAL_LIMITS["runtime"]["memory_bytes"]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"validation": {"unknown": 1}, "runtime": {}},
            "unknown keys",
        ),
        (
            {"validation": {"wall_seconds": 0}, "runtime": {}},
            "greater than zero",
        ),
        (
            {"validation": {"wall_seconds": True}, "runtime": {}},
            "integer or float",
        ),
        (
            {"validation": {"wall_seconds": float("inf")}, "runtime": {}},
            "finite",
        ),
        (
            {"validation": {"wall_seconds": float("nan")}, "runtime": {}},
            "finite",
        ),
        (
            {"validation": {"pids": 1.5}, "runtime": {}},
            "must be an integer",
        ),
    ],
)
def test_limits_fail_closed(overrides: object, message: str) -> None:
    with pytest.raises(LimitConfigurationError, match=message):
        resolve_effective_limits(GLOBAL_LIMITS, overrides)  # type: ignore[arg-type]


def test_candidate_limits_are_resolved_from_global_defaults(tmp_path: Path) -> None:
    resolved = validate_package_contract(
        _package(tmp_path / "candidate"),
        global_limits=GLOBAL_LIMITS,
    )

    assert resolved.effective_limits.validation["wall_seconds"] == 90.0
    assert (
        resolved.effective_limits.validation["memory_bytes"]
        == GLOBAL_LIMITS["validation"]["memory_bytes"]
    )
    assert resolved.effective_limits.runtime == GLOBAL_LIMITS["runtime"]


def test_default_zero_package_uses_the_same_contract_with_empty_overrides() -> None:
    root = Path(__file__).resolve().parents[2] / "scripts" / "site_packages" / "0"

    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)

    assert resolved.limit_overrides.validation == {}
    assert resolved.limit_overrides.runtime == {}
    assert resolved.effective_limits.as_dict() == GLOBAL_LIMITS


def test_dynamic_load_supports_relative_internal_modules(tmp_path: Path) -> None:
    lifecycle = """\
from .helper import VALUE

LIMITS = {"validation": {}, "runtime": {}}

def prepare(ctx):
    ctx.append(VALUE)

def trial(ctx):
    ctx.append(VALUE + 1)
"""
    root = _package(
        tmp_path / "candidate",
        lifecycle=lifecycle,
        extra={"helper.py": "VALUE = 7\n"},
    )
    package = parse_package_contract(PackageTree.capture(root))
    events: list[int] = []

    with load_package_contract(package, root) as loaded:
        loaded.prepare(events)
        loaded.trial(events)

    assert events == [7, 8]


def test_dynamic_load_rejects_runtime_limits_mutation(tmp_path: Path) -> None:
    lifecycle = """\
LIMITS = {"validation": {}, "runtime": {}}
LIMITS.update({"validation": {"wall_seconds": 1}})

def prepare(ctx):
    pass

def trial(ctx):
    pass
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    package = parse_package_contract(PackageTree.capture(root))

    with pytest.raises(LifecycleLoadError, match="differs from its static literal"):
        with load_package_contract(package, root):
            pass


def test_dynamic_load_rejects_changed_materialization(tmp_path: Path) -> None:
    root = _package(tmp_path / "candidate")
    package = parse_package_contract(PackageTree.capture(root))
    (root / "other.txt").write_text("changed", encoding="utf-8")

    with pytest.raises(LifecycleLoadError, match="digest changed"):
        with load_package_contract(package, root):
            pass


def test_dynamic_loader_does_not_reclassify_hook_failures(tmp_path: Path) -> None:
    lifecycle = """\
LIMITS = {"validation": {}, "runtime": {}}
def prepare(ctx): pass
def trial(ctx): raise ValueError("trial body failed")
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    package = parse_package_contract(PackageTree.capture(root))

    with pytest.raises(ValueError, match="trial body failed"):
        with load_package_contract(package, root) as loaded:
            loaded.trial(object())


class _Lease:
    def __init__(self, events: list[str], key: GateKey = GLOBAL_EXECUTION_GATE) -> None:
        self._events = events
        self._key = key
        self._released = False

    @property
    def key(self) -> GateKey:
        return self._key

    @property
    def mode(self) -> GateMode:
        return GateMode.EXCLUSIVE

    @property
    def released(self) -> bool:
        return self._released

    def assert_held(self) -> None:
        if self._released:
            raise RuntimeError("gate is released")

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._events.append("gate_release")

    def __enter__(self) -> _Lease:
        self._events.append("gate_enter")
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.release()


class _GateBackend:
    def __init__(self, events: list[str], *, available: bool = True) -> None:
        self.events = events
        self.available = available

    def acquire_exclusive(
        self,
        key: GateKey,
        *,
        timeout: float | None = None,
    ) -> _Lease | None:
        assert key == GLOBAL_EXECUTION_GATE
        self.events.append("gate_acquire")
        return _Lease(self.events, key) if self.available else None

    def try_acquire_shared(self, key: GateKey) -> None:
        raise AssertionError("validation never takes a shared gate")


class _Transaction(dict[str, object]):
    def __init__(self, events: list[str]) -> None:
        super().__init__()
        self.events = events
        self.rolled_back = False
        self.committed = False

    def rollback(self) -> None:
        self.events.append("rollback")
        self.rolled_back = True
        self.clear()

    def commit(self) -> None:
        self.events.append("commit")
        self.committed = True


@dataclass
class _Ctx:
    db: _Transaction
    events: list[str]
    scratch: Path
    http: object


class _ObservedHttp:
    def __init__(self, invocation: _Invocation | None = None) -> None:
        self.invocation = invocation

    def get(self, url: str, **_kwargs: object) -> object:
        assert self.invocation is not None
        self.invocation.network_urls = (*self.invocation.network_urls, url)
        return object()


class _Invocation:
    def __init__(
        self,
        package: PackageContract,
        root: Path,
        events: list[str],
        *,
        settlement_failure: bool = False,
    ) -> None:
        self.package = package
        self.root = root
        self.events = events
        self.settlement_failure = settlement_failure
        self.network_urls: tuple[str, ...] = ()
        self._load_scope: Any = None

    def load(self) -> LoadedPackage:
        self.events.append("load")
        self._load_scope = load_package_contract(self.package, self.root)
        return self._load_scope.__enter__()

    def invoke(
        self,
        loaded: object,
        hook: str,
        ctx: object,
    ) -> object:
        assert isinstance(loaded, LoadedPackage)
        self.events.append(f"invoke_{hook}")
        return getattr(loaded, hook)(ctx)

    def reset_network_urls(self) -> None:
        self.network_urls = ()

    def close_ingress(self) -> None:
        self.events.append("invocation_close")

    def terminate_and_wait(self) -> None:
        self.events.append("terminate_wait")
        if self._load_scope is not None:
            self._load_scope.__exit__(None, None, None)
            self._load_scope = None

    def assert_settled(self) -> None:
        self.events.append("settled")
        if self.settlement_failure:
            raise RuntimeError("backend still has pending RPCs")


class _Supervisor:
    def __init__(
        self,
        root: Path,
        events: list[str],
        *,
        settlement_failure: bool = False,
    ) -> None:
        self.root = root
        self.events = events
        self.settlement_failure = settlement_failure

    def start(
        self,
        *,
        contract: ResolvedPackageContract,
        source: Path,
        limits: Mapping[str, int | float],
        authorization: ExecutionFence,
    ) -> _Invocation:
        authorization.assert_active()
        self.events.append("supervisor_start")
        assert limits == contract.effective_limits.validation
        assert source == self.root
        return _Invocation(
            contract.package,
            source,
            self.events,
            settlement_failure=self.settlement_failure,
        )


class _QuarantiningSupervisor:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def start(
        self,
        *,
        contract: ResolvedPackageContract,
        source: Path,
        limits: Mapping[str, int | float],
        authorization: ExecutionFence,
    ) -> _Invocation:
        del contract, source, limits
        self.events.append("supervisor_quarantine")
        failure = BackendTerminationUnknown("backend termination is uncertain")
        authorization.quarantine(failure)
        raise RuntimeError("supervisor converted boundary failure") from failure


def _validation_dependencies(
    tmp_path: Path,
    root: Path,
    events: list[str],
    transaction: _Transaction,
    *,
    settlement_failure: bool = False,
) -> dict[str, object]:
    del tmp_path

    @contextmanager
    def transaction_scope(_limits: object) -> Iterator[_Transaction]:
        events.append("begin")
        yield transaction
        events.append("transaction_close")

    def context_factory(**kwargs: object) -> InvocationContext:
        apex_domain_id = kwargs.get("apex_domain_id")
        if apex_domain_id is not None:
            events.append(f"context_apex_{apex_domain_id}")
        events.append("context_create")
        ctx = _Ctx(
            db=kwargs["transaction"],  # type: ignore[arg-type]
            events=events,
            scratch=Path("/scratch"),
            http=object(),
        )
        return InvocationContext(
            ctx,
            lambda: events.append("context_close"),
        )

    return {
        "gate_backend": _GateBackend(events),
        "quarantine": ExecutionGateQuarantine(),
        "fence_check": lambda _transaction, _lease, _contract: events.append(
            "fence_check"
        ),
        "transaction_scope": transaction_scope,
        "context_factory": context_factory,
        "supervisor": _Supervisor(
            root,
            events,
            settlement_failure=settlement_failure,
        ),
    }


def test_validation_runs_prepare_then_trial_in_one_ctx_and_always_rolls_back(
    tmp_path: Path,
) -> None:
    lifecycle = """\
LIMITS = {"validation": {}, "runtime": {}}

def prepare(ctx):
    ctx.events.append("hook_prepare")
    assert ctx.http is not None
    ctx.db["prepared"] = ctx.scratch

def trial(ctx):
    ctx.events.append("hook_trial")
    assert ctx.db["prepared"] == ctx.scratch
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)

    result = validate_lifecycle(
        resolved,
        source=root,
        apex_domain_id=17,
        **_validation_dependencies(tmp_path, root, events, transaction),
    )

    assert result.digest == resolved.digest
    assert transaction.rolled_back
    assert not transaction
    assert events == [
        "gate_acquire",
        "gate_enter",
        "begin",
        "fence_check",
        "supervisor_start",
        "context_apex_17",
        "context_create",
        "load",
        "invoke_prepare",
        "hook_prepare",
        "invoke_trial",
        "hook_trial",
        "context_close",
        "invocation_close",
        "terminate_wait",
        "settled",
        "rollback",
        "transaction_close",
        "gate_release",
    ]


def test_empty_trial_is_success_and_router_is_not_required_to_run(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path / "candidate")
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)

    validate_lifecycle(
        resolved,
        source=root,
        **_validation_dependencies(tmp_path, root, events, transaction),
    )

    assert events.count("invoke_prepare") == 1
    assert events.count("invoke_trial") == 1
    assert transaction.rolled_back


def test_required_target_trial_must_observe_a_successful_helper_request(
    tmp_path: Path,
) -> None:
    lifecycle = """\
LIMITS = {"validation": {}, "runtime": {}}

def prepare(ctx):
    pass

def trial(ctx):
    ctx.http.get("https://example.test/entry")
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)

    events: list[str] = []
    transaction = _Transaction(events)
    dependencies = _validation_dependencies(tmp_path, root, events, transaction)
    def context_factory(**kwargs: object) -> InvocationContext:
        events.append("context_create")
        ctx = _Ctx(
            db=kwargs["transaction"],  # type: ignore[arg-type]
            events=events,
            scratch=Path("/scratch"),
            http=_ObservedHttp(kwargs["invocation"]),  # type: ignore[arg-type]
        )
        return InvocationContext(ctx, lambda: events.append("context_close"))

    dependencies["context_factory"] = context_factory

    validate_lifecycle(
        resolved,
        source=root,
        required_target_urls=("https://example.test/entry",),
        **dependencies,
    )
    assert transaction.rolled_back


def test_required_target_trial_must_cover_every_supplied_entry(
    tmp_path: Path,
) -> None:
    lifecycle = """\
LIMITS = {"validation": {}, "runtime": {}}

def prepare(ctx):
    pass

def trial(ctx):
    ctx.http.get("https://example.test/one")
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)
    dependencies = _validation_dependencies(tmp_path, root, events, transaction)

    def context_factory(**kwargs: object) -> InvocationContext:
        ctx = _Ctx(
            db=kwargs["transaction"],  # type: ignore[arg-type]
            events=events,
            scratch=Path("/scratch"),
            http=_ObservedHttp(kwargs["invocation"]),  # type: ignore[arg-type]
        )
        return InvocationContext(ctx, lambda: events.append("context_close"))

    dependencies["context_factory"] = context_factory
    with pytest.raises(ValidationTargetEvidenceMissing):
        validate_lifecycle(
            resolved,
            source=root,
            required_target_urls=(
                "https://example.test/one",
                "https://example.test/two",
            ),
            **dependencies,
        )
    assert transaction.rolled_back


def test_missing_required_target_evidence_revises_and_rolls_back(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path / "candidate")
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)

    with pytest.raises(ValidationTargetEvidenceMissing):
        validate_lifecycle(
            resolved,
            source=root,
            required_target_urls=("https://example.test/entry",),
            **_validation_dependencies(tmp_path, root, events, transaction),
        )

    assert transaction.rolled_back
    assert events.index("settled") < events.index("rollback")


def test_failed_prepare_does_not_run_trial_or_retry(tmp_path: Path) -> None:
    lifecycle = """\
LIMITS = {"validation": {}, "runtime": {}}

def prepare(ctx):
    ctx.events.append("hook_prepare")
    raise RuntimeError("prepare failed")

def trial(ctx):
    ctx.events.append("hook_trial")
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)

    with pytest.raises(RuntimeError, match="prepare failed"):
        validate_lifecycle(
            resolved,
            source=root,
            **_validation_dependencies(tmp_path, root, events, transaction),
        )

    assert events.count("hook_prepare") == 1
    assert "invoke_trial" not in events
    assert transaction.rolled_back
    assert events.index("settled") < events.index("rollback")


def test_trial_and_settlement_failures_still_rollback(tmp_path: Path) -> None:
    lifecycle = """\
LIMITS = {"validation": {}, "runtime": {}}

def prepare(ctx):
    pass

def trial(ctx):
    raise ValueError("trial failed")
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)

    with pytest.raises(ExceptionGroup) as captured:
        validate_lifecycle(
            resolved,
            source=root,
            **_validation_dependencies(
                tmp_path,
                root,
                events,
                transaction,
                settlement_failure=True,
            ),
        )

    assert {type(item) for item in captured.value.exceptions} == {
        ValueError,
        RuntimeError,
    }
    assert transaction.rolled_back
    assert events.index("terminate_wait") < events.index("rollback")


def test_validation_authorization_adopts_global_lease_on_quarantine(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path / "candidate")
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)
    dependencies = _validation_dependencies(tmp_path, root, events, transaction)
    quarantine = dependencies["quarantine"]
    dependencies["supervisor"] = _QuarantiningSupervisor(events)

    with pytest.raises(ExceptionGroup, match="validation and cleanup failed"):
        validate_lifecycle(
            resolved,
            source=root,
            **dependencies,
        )

    assert isinstance(quarantine, ExecutionGateQuarantine)
    assert quarantine.poisoned
    assert quarantine.held_count == 1
    assert "gate_release" not in events
    assert transaction.rolled_back


def test_database_unavailable_never_loads_candidate(tmp_path: Path) -> None:
    marker = tmp_path / "imported"
    lifecycle = f"""\
from pathlib import Path
Path({str(marker)!r}).write_text("loaded", encoding="utf-8")
LIMITS = {{"validation": {{}}, "runtime": {{}}}}
def prepare(ctx): pass
def trial(ctx): pass
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []

    @contextmanager
    def unavailable_transaction(_limits: object) -> Iterator[_Transaction]:
        events.append("begin")
        raise ConnectionError("database unavailable")
        yield _Transaction(events)  # pragma: no cover

    with pytest.raises(ConnectionError, match="database unavailable"):
        validate_lifecycle(
            resolved,
            source=root,
            gate_backend=_GateBackend(events),
            quarantine=ExecutionGateQuarantine(),
            fence_check=lambda _transaction, _lease, _contract: None,
            transaction_scope=unavailable_transaction,
            context_factory=lambda **_kwargs: pytest.fail("ctx must not be created"),
            supervisor=_Supervisor(root, events),
        )

    assert "supervisor_start" not in events
    assert "load" not in events
    assert not marker.exists()


def test_unavailable_global_gate_starts_nothing(tmp_path: Path) -> None:
    root = _package(tmp_path / "candidate")
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []

    with pytest.raises(ValidationGateUnavailable):
        validate_lifecycle(
            resolved,
            source=root,
            gate_backend=_GateBackend(events, available=False),
            quarantine=ExecutionGateQuarantine(),
            fence_check=lambda _transaction, _lease, _contract: pytest.fail(
                "no fence check"
            ),
            transaction_scope=lambda: pytest.fail("no transaction"),  # type: ignore[arg-type]
            context_factory=lambda **_kwargs: pytest.fail("no context"),
            supervisor=_Supervisor(root, events),
        )

    assert events == ["gate_acquire"]


class _ActivationGateBackend:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def acquire_exclusive(
        self,
        key: GateKey,
        *,
        timeout: float | None = None,
    ) -> _Lease:
        del timeout
        self.events.append(
            "acquire_global" if key == GLOBAL_EXECUTION_GATE else "acquire_package"
        )
        return _Lease(self.events, key)

    def try_acquire_shared(self, key: GateKey) -> None:
        raise AssertionError(f"unexpected shared gate: {key}")


def test_accepted_prepare_never_runs_trial_and_activates_after_cleanup(
    tmp_path: Path,
) -> None:
    lifecycle = """\
LIMITS = {"validation": {}, "runtime": {}}

def prepare(ctx):
    ctx.events.append("hook_prepare")
    ctx.db["installed"] = True

def trial(ctx):
    raise AssertionError("accepted publication must not run trial")
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)
    dependencies = _validation_dependencies(tmp_path, root, events, transaction)

    @contextmanager
    def committing_transaction(
        _limits: object,
        package_id: int,
    ) -> Iterator[_Transaction]:
        assert package_id == 7
        events.append("begin")
        yield transaction

    def activate(active_transaction: object) -> str:
        events.append("activate")
        assert active_transaction is transaction
        assert transaction["installed"] is True
        transaction["status"] = "active"
        return "activated"

    result = execute_accepted_prepare(
        resolved,
        package_id=7,
        source=root,
        apex_domain_id=17,
        gate_backend=_ActivationGateBackend(events),
        quarantine=dependencies["quarantine"],  # type: ignore[arg-type]
        fence_check=lambda _transaction, global_lease, package_lease, _contract: (
            events.append("fence_check")
        ),
        transaction_scope=committing_transaction,
        context_factory=dependencies["context_factory"],  # type: ignore[arg-type]
        supervisor=dependencies["supervisor"],  # type: ignore[arg-type]
        activate=activate,
    )

    assert result == "activated"
    assert "invoke_trial" not in events
    assert "context_apex_17" in events
    assert "rollback" not in events
    assert events.index("settled") < events.index("activate") < events.index("commit")
    assert events[:6] == [
        "acquire_global",
        "gate_enter",
        "acquire_package",
        "gate_enter",
        "begin",
        "fence_check",
    ]


def test_failed_accepted_prepare_rolls_back_without_activation_or_trial(
    tmp_path: Path,
) -> None:
    lifecycle = """\
LIMITS = {"validation": {}, "runtime": {}}
def prepare(ctx):
    raise RuntimeError("installation failed")
def trial(ctx):
    raise AssertionError("formal prepare must not run trial")
"""
    root = _package(tmp_path / "candidate", lifecycle=lifecycle)
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)
    dependencies = _validation_dependencies(tmp_path, root, events, transaction)

    @contextmanager
    def transaction_scope(
        _limits: object,
        package_id: int,
    ) -> Iterator[_Transaction]:
        assert package_id == 7
        yield transaction

    with pytest.raises(AcceptedPrepareFailed) as failure:
        execute_accepted_prepare(
            resolved,
            package_id=7,
            source=root,
            gate_backend=_ActivationGateBackend(events),
            quarantine=dependencies["quarantine"],  # type: ignore[arg-type]
            fence_check=lambda _transaction, _global, _package, _contract: None,
            transaction_scope=transaction_scope,
            context_factory=dependencies["context_factory"],  # type: ignore[arg-type]
            supervisor=dependencies["supervisor"],  # type: ignore[arg-type]
            activate=lambda _transaction: pytest.fail("activation must not run"),
        )

    assert "installation failed" in repr(failure.value.__cause__)
    assert transaction.rolled_back
    assert not transaction.committed
    assert "invoke_trial" not in events


def test_accepted_prepare_authorization_adopts_both_leases_on_quarantine(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path / "candidate")
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []
    transaction = _Transaction(events)
    dependencies = _validation_dependencies(tmp_path, root, events, transaction)
    quarantine = dependencies["quarantine"]

    @contextmanager
    def transaction_scope(
        _limits: object,
        package_id: int,
    ) -> Iterator[_Transaction]:
        assert package_id == 7
        yield transaction

    with pytest.raises(AcceptedPrepareFailed, match="failed before COMMIT"):
        execute_accepted_prepare(
            resolved,
            package_id=7,
            source=root,
            gate_backend=_ActivationGateBackend(events),
            quarantine=quarantine,  # type: ignore[arg-type]
            fence_check=lambda _transaction, _global, _package, _contract: None,
            transaction_scope=transaction_scope,
            context_factory=dependencies["context_factory"],  # type: ignore[arg-type]
            supervisor=_QuarantiningSupervisor(events),
            activate=lambda _transaction: pytest.fail("activation must not run"),
        )

    assert isinstance(quarantine, ExecutionGateQuarantine)
    assert quarantine.poisoned
    assert quarantine.held_count == 2
    assert "gate_release" not in events
    assert transaction.rolled_back


def test_indeterminate_activation_commit_is_not_reported_as_rollback(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path / "candidate")
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []

    class UncertainTransaction(_Transaction):
        def commit(self) -> None:
            events.append("commit_unknown")
            raise CommitOutcomeUnknown("commit response lost")

    transaction = UncertainTransaction(events)
    dependencies = _validation_dependencies(tmp_path, root, events, transaction)

    @contextmanager
    def transaction_scope(
        _limits: object,
        package_id: int,
    ) -> Iterator[UncertainTransaction]:
        assert package_id == 7
        yield transaction

    with pytest.raises(ActivationCommitOutcomeUnknown) as failure:
        execute_accepted_prepare(
            resolved,
            package_id=7,
            source=root,
            gate_backend=_ActivationGateBackend(events),
            quarantine=dependencies["quarantine"],  # type: ignore[arg-type]
            fence_check=lambda _transaction, _global, _package, _contract: None,
            transaction_scope=transaction_scope,
            context_factory=dependencies["context_factory"],  # type: ignore[arg-type]
            supervisor=dependencies["supervisor"],  # type: ignore[arg-type]
            activate=lambda _transaction: events.append("activate"),
        )

    assert "commit response lost" in repr(failure.value.__cause__)
    assert "activate" in events
    assert "commit_unknown" in events
    assert "rollback" not in events


def test_deterministic_pre_commit_rejection_rolls_back_and_does_not_reconcile(
    tmp_path: Path,
) -> None:
    root = _package(tmp_path / "candidate")
    resolved = validate_package_contract(root, global_limits=GLOBAL_LIMITS)
    events: list[str] = []

    class RejectedTransaction(_Transaction):
        def commit(self) -> None:
            events.append("commit_rejected")
            raise RuntimeError("transaction is not committable")

    transaction = RejectedTransaction(events)
    dependencies = _validation_dependencies(tmp_path, root, events, transaction)

    @contextmanager
    def transaction_scope(
        _limits: object,
        package_id: int,
    ) -> Iterator[RejectedTransaction]:
        assert package_id == 7
        yield transaction

    with pytest.raises(AcceptedPrepareFailed) as failure:
        execute_accepted_prepare(
            resolved,
            package_id=7,
            source=root,
            gate_backend=_ActivationGateBackend(events),
            quarantine=dependencies["quarantine"],  # type: ignore[arg-type]
            fence_check=lambda _transaction, _global, _package, _contract: None,
            transaction_scope=transaction_scope,
            context_factory=dependencies["context_factory"],  # type: ignore[arg-type]
            supervisor=dependencies["supervisor"],  # type: ignore[arg-type]
            activate=lambda _transaction: events.append("activate"),
        )

    assert "transaction is not committable" in repr(failure.value.__cause__)
    assert events.count("rollback") == 1
    assert "commit_rejected" in events


def test_global_lifecycle_defaults_are_complete_and_have_no_hard_ceiling() -> None:
    from webarchiver.application.runtime_settings import SETTING_SPECS

    enormous = 10**18
    settings = Settings(
        site_ai_validation_memory_bytes=enormous,
        site_ai_runtime_rpc_bytes=enormous,
    )

    limits = global_lifecycle_limits(settings)

    expected_keys = {
        "wall_seconds",
        "memory_bytes",
        "pids",
        "scratch_bytes",
        "result_bytes",
        "log_bytes",
        "rpc_bytes",
    }
    assert set(limits.validation) == expected_keys
    assert set(limits.runtime) == expected_keys
    assert limits.validation["memory_bytes"] == enormous
    assert limits.runtime["rpc_bytes"] == enormous
    assert all(
        spec.maximum is None
        for key, spec in SETTING_SPECS.items()
        if key.startswith("site_ai_validation_") or key.startswith("site_ai_runtime_")
    )


def test_registered_plan_probe_uses_exact_production_request_shape() -> None:
    requests: list[dict[str, object]] = []

    class Transaction:
        def helper_execute(self, statement, parameters, *, max_rows):
            assert "ONLY public.crawl_plans" in statement
            assert parameters == (7,)
            assert max_rows == 16
            return PlatformResult(
                columns=("id", "entrypoint"),
                rows=((11, "refresh"),),
            )

    class Invocation:
        def invoke_router(self, request):
            requests.append(dict(request))

    _probe_registered_plan_routes(
        transaction=Transaction(),  # type: ignore[arg-type]
        invocation=Invocation(),  # type: ignore[arg-type]
        context=InvocationContext(
            value=object(),
            close=lambda: None,
            apex_domain_id=7,
            apex_hostname="example.test",
        ),
    )

    assert requests == [
        {
            "kind": "plan",
            "entrypoint": "refresh",
            "plan_id": 11,
            "apex_domain_id": 7,
            "apex_hostname": "example.test",
            "budget": {"max_fetches": 1, "max_seconds": 15.0},
        }
    ]
