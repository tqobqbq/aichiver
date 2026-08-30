from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.application.execution.coordination.leadership import (
    CoordinatorLeadershipUnavailable,
    PostgresCoordinatorLeadership,
)
from aichiver.composition.coordinator import build_coordinator_runtime
from aichiver.composition.coordinator_learning import CoordinatorLearningRuntime
from aichiver.composition.execution import (
    ProductionExecutionRuntime,
    compose_execution_runtime,
)
from aichiver.composition.package_bootstrap import (
    bootstrap_execution_package_sources,
)
from aichiver.learning.discovery.policy import (
    LearningMode,
    TopicLearningPolicy,
    load_topic_learning_policy,
)
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import ModelFamilies
from aichiver.site_ai.extensions.frontier import (
    PURE_ID_URGENCY_POLICY_VERSION,
    URGENCY_MAX,
    FrontierUrgencyFacts,
)
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.frontend import FrontendReleaseRepository
from aichiver.site_ai.runtime.recovery import hold_process_url_rollover_fence
from aichiver.site_ai.runtime.worker import TrustedPackageWorker
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository


def _storage_graph(tmp_path: Path):
    project = tmp_path / "project"
    default_package = project / "scripts/site_packages/0"
    default_package.mkdir(parents=True)
    (default_package / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (default_package / "lifecycle.py").write_text(
        "def prepare(ctx): return None\ndef trial(ctx): return None\n",
        encoding="utf-8",
    )
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default_package,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    exports = CommitExportStore(layout, repository)
    return layout, repository, exports


def _sources(layout: PackageLayout, exports: CommitExportStore):
    return bootstrap_execution_package_sources(
        layout=layout,
        releases=exports,
        session_factory=lambda: None,  # Package 0 never opens a DB session.
        application_deployment_revision="test-deployment",
    )


def _learning_runtime(
    tmp_path: Path,
    policy: TopicLearningPolicy,
) -> CoordinatorLearningRuntime:
    if policy.mode is LearningMode.DISABLED:
        return CoordinatorLearningRuntime(
            policy=policy,
            checkpoint_store=None,
            families=None,
            checkpoint_every_updates=100,
        )
    return CoordinatorLearningRuntime(
        policy=policy,
        checkpoint_store=FamilyCheckpointStore(tmp_path / "learning.waft"),
        families=ModelFamilies.fresh(),
        checkpoint_every_updates=100,
    )


def test_execution_composition_has_no_authoring_or_candidate_store(
    tmp_path: Path,
) -> None:
    layout, repository, exports = _storage_graph(tmp_path)
    sources = _sources(layout, exports)
    worker = TrustedPackageWorker()
    frontend_repository = FrontendReleaseRepository()
    runtime = compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=0,
        operation_worker=worker,
        frontend_repository=frontend_repository,
    )
    try:
        assert runtime.frontier_runner.operation_executor is worker
        assert (
            runtime.frontier_runner.rollover_fence
            is hold_process_url_rollover_fence
        )
        assert runtime.periodic_runner.operation_executor is worker
        assert runtime.frontend_runtime.worker is worker
        assert runtime.package_render_service.worker is worker
        assert runtime.frontend_runtime.repository is frontend_repository
        assert callable(runtime.frontend_runtime.releases.current)
        assert not hasattr(runtime.frontend_runtime.releases, "activate")
        assert not hasattr(runtime.frontend_runtime.releases, "verify_release")
        assert not hasattr(runtime.frontend_runtime.releases, "pointer_commit")
        reader = runtime.frontend_runtime.releases._CurrentPackageSnapshots__reader
        assert type(reader) is CurrentReleaseReader
        assert reader._exports is exports
        assert not hasattr(reader, "activate")
        assert not hasattr(reader, "materialize")
        assert runtime.status_snapshot().ready is True
        assert not hasattr(runtime, "layout")
        assert not hasattr(runtime, "repository")
        assert not hasattr(runtime, "releases")
        assert not hasattr(runtime, "session_scope")
        assert not hasattr(runtime, "operation_runtime")
        assert not hasattr(runtime, "runner")
        assert not hasattr(runtime, "candidates")
        assert not hasattr(runtime, "generator")
    finally:
        runtime.close()
    assert runtime.status_snapshot().state == "stopped"


def test_execution_composition_owns_the_page_reward_worker_entrypoint(
    tmp_path: Path,
) -> None:
    layout, _repository, exports = _storage_graph(tmp_path)
    sources = _sources(layout, exports)
    runtime = compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=0,
    )
    try:
        worker = runtime.frontier_runner.operation_executor
        assert worker.target == (
            "aichiver.composition.execution_worker_entrypoint:"
            "dispatch_execution_envelope"
        )
    finally:
        runtime.close()


def test_execution_composition_rejects_mismatched_storage_graph(
    tmp_path: Path,
) -> None:
    layout, repository, exports = _storage_graph(tmp_path)
    other_layout = PackageLayout(
        state_root=tmp_path / "other-state",
        default_package_root=layout.default_package_root,
        project_root=layout.project_root,
    )

    with pytest.raises(ValueError, match="must agree"):
        bootstrap_execution_package_sources(
            layout=other_layout,
            releases=exports,
            session_factory=lambda: None,
            application_deployment_revision="test-deployment",
        )


def test_execution_runtime_releases_injected_leadership_once(
    tmp_path: Path,
) -> None:
    layout, repository, exports = _storage_graph(tmp_path)
    sources = _sources(layout, exports)
    closed: list[object] = []

    class Leadership:
        def assert_held(self) -> None:
            return None

        def close(self) -> None:
            closed.append(self)

    leadership = Leadership()
    runtime = compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=0,
        coordinator_leadership=leadership,
    )

    assert runtime.frontier_runner.leadership is leadership
    assert runtime.periodic_runner.leadership is leadership
    runtime.close()
    runtime.close()
    assert closed == [leadership]


def test_execution_runtime_closes_runner_auxiliary_learning_and_leadership() -> None:
    closed: list[str] = []

    class Resource:
        def __init__(self, name: str) -> None:
            self.name = name

        def close(self) -> None:
            closed.append(self.name)

    runtime = ProductionExecutionRuntime(
        _execution_controller=object(),  # type: ignore[arg-type]
        frontier_runner=Resource("runner"),  # type: ignore[arg-type]
        periodic_runner=object(),  # type: ignore[arg-type]
        frontend_runtime=object(),  # type: ignore[arg-type]
        package_render_service=object(),  # type: ignore[arg-type]
        archive_service=Resource("archive"),  # type: ignore[arg-type]
        learning_runtime=Resource("learning"),  # type: ignore[arg-type]
        _auxiliary_resources=(Resource("auxiliary"),),
        _coordinator_leadership=Resource("leadership"),  # type: ignore[arg-type]
    )

    runtime.close()
    runtime.close()

    assert closed == [
        "runner",
        "archive",
        "auxiliary",
        "learning",
        "leadership",
    ]
    assert runtime.status_snapshot().state == "stopped"


def test_execution_runtime_retries_runner_before_closing_dependent_owners() -> None:
    closed: list[str] = []

    class Resource:
        def __init__(self, name: str, *, failures: int = 0) -> None:
            self.name = name
            self.failures = failures

        def close(self) -> None:
            closed.append(self.name)
            if self.failures:
                self.failures -= 1
                raise RuntimeError(f"{self.name} close failed")

    runtime = ProductionExecutionRuntime(
        _execution_controller=object(),  # type: ignore[arg-type]
        frontier_runner=Resource("runner", failures=1),  # type: ignore[arg-type]
        periodic_runner=object(),  # type: ignore[arg-type]
        frontend_runtime=object(),  # type: ignore[arg-type]
        package_render_service=object(),  # type: ignore[arg-type]
        archive_service=Resource("archive"),  # type: ignore[arg-type]
        learning_runtime=Resource("learning"),  # type: ignore[arg-type]
        _coordinator_leadership=Resource("leadership"),  # type: ignore[arg-type]
    )

    with pytest.raises(ExceptionGroup) as captured:
        runtime.close()

    assert closed == ["runner"]
    assert [str(failure) for failure in captured.value.exceptions] == [
        "runner close failed",
    ]
    assert runtime.status_snapshot().state == "stopping"

    runtime.close()

    assert closed == ["runner", "runner", "archive", "learning", "leadership"]
    assert runtime.status_snapshot().state == "stopped"


def test_execution_runtime_closes_archive_only_after_runner_drain() -> None:
    closed: list[str] = []

    class Resource:
        def __init__(self, name: str, *, failures: int = 0) -> None:
            self.name = name
            self.failures = failures

        def close(self) -> None:
            closed.append(self.name)
            if self.failures:
                self.failures -= 1
                raise RuntimeError(f"{self.name} close failed")

    runtime = ProductionExecutionRuntime(
        _execution_controller=object(),  # type: ignore[arg-type]
        frontier_runner=Resource("runner"),  # type: ignore[arg-type]
        periodic_runner=object(),  # type: ignore[arg-type]
        frontend_runtime=object(),  # type: ignore[arg-type]
        package_render_service=object(),  # type: ignore[arg-type]
        archive_service=Resource("archive", failures=1),  # type: ignore[arg-type]
        learning_runtime=Resource("learning"),  # type: ignore[arg-type]
        _coordinator_leadership=Resource("leadership"),  # type: ignore[arg-type]
    )

    with pytest.raises(ExceptionGroup) as captured:
        runtime.close()

    assert closed == ["runner", "archive"]
    assert [str(failure) for failure in captured.value.exceptions] == [
        "archive close failed",
    ]

    runtime.close()

    assert closed == [
        "runner",
        "archive",
        "archive",
        "learning",
        "leadership",
    ]


def test_execution_runtime_retries_only_the_failed_auxiliary() -> None:
    closed: list[str] = []

    class Resource:
        def __init__(self, name: str, *, failures: int = 0) -> None:
            self.name = name
            self.failures = failures

        def close(self) -> None:
            closed.append(self.name)
            if self.failures:
                self.failures -= 1
                raise RuntimeError(f"{self.name} close failed")

    runtime = ProductionExecutionRuntime(
        _execution_controller=object(),  # type: ignore[arg-type]
        frontier_runner=Resource("runner"),  # type: ignore[arg-type]
        periodic_runner=object(),  # type: ignore[arg-type]
        frontend_runtime=object(),  # type: ignore[arg-type]
        package_render_service=object(),  # type: ignore[arg-type]
        archive_service=Resource("archive"),  # type: ignore[arg-type]
        learning_runtime=Resource("learning"),  # type: ignore[arg-type]
        _auxiliary_resources=(
            Resource("auxiliary-one"),
            Resource("auxiliary-two", failures=1),
        ),
        _coordinator_leadership=Resource("leadership"),  # type: ignore[arg-type]
    )

    with pytest.raises(ExceptionGroup, match="shutdown failed"):
        runtime.close()
    assert closed == ["runner", "archive", "auxiliary-one", "auxiliary-two"]

    runtime.close()

    assert closed == [
        "runner",
        "archive",
        "auxiliary-one",
        "auxiliary-two",
        "auxiliary-two",
        "learning",
        "leadership",
    ]


def test_execution_runtime_never_releases_leadership_before_learning_closes() -> None:
    closed: list[str] = []

    class Resource:
        def __init__(self, name: str, *, fail: bool = False) -> None:
            self.name = name
            self.fail = fail

        def close(self) -> None:
            closed.append(self.name)
            if self.fail:
                raise RuntimeError(f"{self.name} close failed")

    learning = Resource("learning", fail=True)
    leadership = Resource("leadership", fail=True)
    runtime = ProductionExecutionRuntime(
        _execution_controller=object(),  # type: ignore[arg-type]
        frontier_runner=Resource("runner"),  # type: ignore[arg-type]
        periodic_runner=object(),  # type: ignore[arg-type]
        frontend_runtime=object(),  # type: ignore[arg-type]
        package_render_service=object(),  # type: ignore[arg-type]
        archive_service=Resource("archive"),  # type: ignore[arg-type]
        learning_runtime=learning,  # type: ignore[arg-type]
        _coordinator_leadership=leadership,  # type: ignore[arg-type]
    )

    with pytest.raises(ExceptionGroup) as captured:
        runtime.close()

    assert closed == ["runner", "archive", "learning"]
    assert [str(failure) for failure in captured.value.exceptions] == [
        "learning close failed",
    ]
    status = runtime.status_snapshot()
    assert status.state == "stopping"
    assert status.available is False
    assert status.ready is False
    assert status.degraded is True
    assert status.error_kind == "RuntimeError"

    learning.fail = False
    with pytest.raises(ExceptionGroup) as captured:
        runtime.close()

    assert closed == [
        "runner",
        "archive",
        "learning",
        "learning",
        "leadership",
    ]
    assert [str(failure) for failure in captured.value.exceptions] == [
        "leadership close failed",
    ]
    assert runtime.status_snapshot().state == "stopping"

    leadership.fail = False
    runtime.close()

    assert closed == [
        "runner",
        "archive",
        "learning",
        "learning",
        "leadership",
        "leadership",
    ]
    assert runtime.status_snapshot().state == "stopped"


def test_execution_composition_rejects_learning_on_only_one_side(
    tmp_path: Path,
) -> None:
    layout, _repository, exports = _storage_graph(tmp_path)
    sources = _sources(layout, exports)
    learning = _learning_runtime(
        tmp_path,
        replace(load_topic_learning_policy(), mode=LearningMode.ACTIVE),
    )
    worker = TrustedPackageWorker(learning_handler=learning)

    try:
        with pytest.raises(
            ValueError,
            match="must use the coordinator learning runtime",
        ):
            compose_execution_runtime(
                layout=sources.layout,
                current_packages=sources.current_packages,
                sweep_min_round_interval_seconds=0,
                operation_worker=worker,
                learning_runtime=None,
            )
    finally:
        learning.close()


def test_coordinator_builder_exposes_leadership_contention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_factory: object) -> object:
        raise CoordinatorLeadershipUnavailable("already held")

    monkeypatch.setattr(PostgresCoordinatorLeadership, "acquire", refuse)

    with pytest.raises(CoordinatorLeadershipUnavailable, match="already held"):
        build_coordinator_runtime()


def test_coordinator_builder_injects_one_learning_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aichiver.composition.coordinator as coordinator_module

    closed: list[str] = []

    class Leadership:
        def close(self) -> None:
            closed.append("leadership")

    leadership = Leadership()
    learning = _learning_runtime(
        tmp_path,
        replace(load_topic_learning_policy(), mode=LearningMode.ACTIVE),
    )
    execution = object()
    matcher_snapshot = lambda: None
    refreshes: list[object] = []
    starts: list[str] = []

    class Session:
        def __enter__(self) -> object:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    session = Session()
    matcher = SimpleNamespace(
        snapshot=matcher_snapshot,
        refresh_if_changed=refreshes.append,
        start=lambda: starts.append("matcher"),
        close=lambda: closed.append("matcher"),
    )
    received: dict[str, object] = {}

    monkeypatch.setattr(
        PostgresCoordinatorLeadership,
        "acquire",
        lambda _factory: leadership,
    )
    monkeypatch.setattr(
        coordinator_module,
        "learning_settings",
        lambda: SimpleNamespace(
            learning_checkpoint_path="model.waft",
            learning_checkpoint_every_updates=37,
        ),
    )
    monkeypatch.setattr(
        coordinator_module,
        "build_topic_keyword_matcher_runtime",
        lambda **_kwargs: matcher,
    )
    monkeypatch.setattr(
        coordinator_module,
        "DirectSessionLocal",
        lambda: session,
    )

    def build_learning(**kwargs: object) -> CoordinatorLearningRuntime:
        received["learning_kwargs"] = kwargs
        return learning

    def build_execution(**kwargs: object) -> object:
        received["execution_kwargs"] = kwargs
        return execution

    monkeypatch.setattr(
        coordinator_module,
        "build_coordinator_learning_runtime",
        build_learning,
    )
    monkeypatch.setattr(
        coordinator_module,
        "build_execution_runtime",
        build_execution,
    )

    assert build_coordinator_runtime() is execution
    assert received == {
        "learning_kwargs": {
            "model_path": "model.waft",
            "checkpoint_every_updates": 37,
            "keyword_matcher_snapshot": matcher_snapshot,
            "page_rebuild_samples": coordinator_module._page_rebuild_samples,
        },
        "execution_kwargs": {
            "coordinator_leadership": leadership,
            "learning_runtime": learning,
            "auxiliary_resources": (matcher,),
        },
    }
    assert refreshes == [session]
    assert starts == ["matcher"]
    assert closed == []
    learning.close()
    leadership.close()


def test_disabled_coordinator_does_not_start_matcher_polling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aichiver.composition.coordinator as coordinator_module

    learning = _learning_runtime(tmp_path, load_topic_learning_policy())
    leadership = SimpleNamespace(close=lambda: None)
    events: list[str] = []
    matcher = SimpleNamespace(
        snapshot=lambda: None,
        refresh_if_changed=lambda _db: events.append("refresh"),
        start=lambda: events.append("start"),
        close=lambda: events.append("close"),
    )
    received: dict[str, object] = {}

    monkeypatch.setattr(
        PostgresCoordinatorLeadership,
        "acquire",
        lambda _factory: leadership,
    )
    monkeypatch.setattr(
        coordinator_module,
        "learning_settings",
        lambda: SimpleNamespace(
            learning_checkpoint_path="model.waft",
            learning_checkpoint_every_updates=37,
        ),
    )
    monkeypatch.setattr(
        coordinator_module,
        "build_topic_keyword_matcher_runtime",
        lambda **_kwargs: matcher,
    )
    monkeypatch.setattr(
        coordinator_module,
        "build_coordinator_learning_runtime",
        lambda **_kwargs: learning,
    )
    monkeypatch.setattr(
        coordinator_module,
        "DirectSessionLocal",
        lambda: pytest.fail("disabled learning must not open a matcher Session"),
    )
    monkeypatch.setattr(
        coordinator_module,
        "build_execution_runtime",
        lambda **kwargs: received.update(kwargs) or object(),
    )

    build_coordinator_runtime()

    assert events == []
    assert received["auxiliary_resources"] == (matcher,)
    learning.close()


def test_unavailable_matcher_disables_only_the_keyword_channel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aichiver.composition.coordinator as coordinator_module

    learning = _learning_runtime(tmp_path, load_topic_learning_policy())
    leadership = SimpleNamespace(close=lambda: None)
    received: dict[str, object] = {}

    monkeypatch.setattr(
        PostgresCoordinatorLeadership,
        "acquire",
        lambda _factory: leadership,
    )
    monkeypatch.setattr(
        coordinator_module,
        "learning_settings",
        lambda: SimpleNamespace(
            learning_checkpoint_path="model.waft",
            learning_checkpoint_every_updates=37,
        ),
    )

    def unavailable(**_kwargs: object) -> object:
        raise OSError("topic profile unavailable")

    monkeypatch.setattr(
        coordinator_module,
        "build_topic_keyword_matcher_runtime",
        unavailable,
    )

    def build_learning(**kwargs: object) -> CoordinatorLearningRuntime:
        received["matcher_snapshot"] = kwargs["keyword_matcher_snapshot"]
        return learning

    monkeypatch.setattr(
        coordinator_module,
        "build_coordinator_learning_runtime",
        build_learning,
    )
    monkeypatch.setattr(
        coordinator_module,
        "build_execution_runtime",
        lambda **kwargs: received.update(kwargs) or object(),
    )

    build_coordinator_runtime()

    assert received["matcher_snapshot"] is None
    assert received["auxiliary_resources"] == ()
    learning.close()


def test_coordinator_build_failure_closes_started_poller_before_owners(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aichiver.composition.coordinator as coordinator_module

    events: list[str] = []
    leadership = SimpleNamespace(close=lambda: events.append("leadership"))
    learning = SimpleNamespace(
        enabled=True,
        close=lambda: events.append("learning"),
    )
    matcher = SimpleNamespace(
        snapshot=lambda: None,
        refresh_if_changed=lambda _db: events.append("refresh"),
        start=lambda: events.append("start"),
        close=lambda: events.append("matcher"),
    )

    class Session:
        def __enter__(self) -> object:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(
        PostgresCoordinatorLeadership,
        "acquire",
        lambda _factory: leadership,
    )
    monkeypatch.setattr(
        coordinator_module,
        "learning_settings",
        lambda: SimpleNamespace(
            learning_checkpoint_path="model.waft",
            learning_checkpoint_every_updates=37,
        ),
    )
    monkeypatch.setattr(
        coordinator_module,
        "build_topic_keyword_matcher_runtime",
        lambda **_kwargs: matcher,
    )
    monkeypatch.setattr(
        coordinator_module,
        "build_coordinator_learning_runtime",
        lambda **_kwargs: learning,
    )
    monkeypatch.setattr(coordinator_module, "DirectSessionLocal", Session)
    monkeypatch.setattr(
        coordinator_module,
        "build_execution_runtime",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("build failed")),
    )

    with pytest.raises(RuntimeError, match="build failed"):
        build_coordinator_runtime()

    assert events == [
        "refresh",
        "start",
        "matcher",
        "learning",
        "leadership",
    ]


def test_disabled_policy_injects_pure_id_high_recall_sweep(
    tmp_path: Path,
) -> None:
    layout, _repository, exports = _storage_graph(tmp_path)
    sources = _sources(layout, exports)
    runtime = compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=0,
        learning_runtime=_learning_runtime(
            tmp_path,
            load_topic_learning_policy(),
        ),
    )
    learning = runtime.learning_runtime
    assert learning is not None
    try:
        sweep = runtime.frontier_runner.sweep_policy
        assert sweep.urgency_policy_version == PURE_ID_URGENCY_POLICY_VERSION
        assert sweep.threshold_initial == 0
        assert sweep.urgency(
            FrontierUrgencyFacts(0, 0, 0, 1, 1, 2)
        ) == URGENCY_MAX
        assert learning.enabled is False
        assert runtime.frontier_runner.operation_executor.learning_handler is learning
    finally:
        runtime.close()
    assert learning.status_snapshot().state == "stopped"


def test_active_policy_is_adapted_to_the_neutral_frontier_port(
    tmp_path: Path,
) -> None:
    layout, _repository, exports = _storage_graph(tmp_path)
    sources = _sources(layout, exports)
    policy = replace(load_topic_learning_policy(), mode=LearningMode.ACTIVE)
    learning = _learning_runtime(tmp_path, policy)
    runtime = compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=0,
        learning_runtime=learning,
    )
    try:
        sweep = runtime.frontier_runner.sweep_policy
        assert sweep.urgency_policy_version == policy.urgency_policy_version
        assert sweep.threshold_initial == policy.sweep.threshold_initial
        assert sweep.threshold_min == policy.sweep.threshold_min
        assert sweep.urgency(
            FrontierUrgencyFacts(0, 0, 0, None, None, 100)
        ) == URGENCY_MAX
        assert runtime.learning_runtime is learning
        assert runtime.frontier_runner.operation_executor.learning_handler is learning
        assert runtime.frontier_runner.fast_feedback is learning
    finally:
        runtime.close()
    assert learning.status_snapshot().state == "stopped"


def test_invalid_urgency_scale_contract_falls_back_to_pure_id(
    tmp_path: Path,
) -> None:
    layout, _repository, exports = _storage_graph(tmp_path)
    sources = _sources(layout, exports)
    active = replace(load_topic_learning_policy(), mode=LearningMode.ACTIVE)
    malformed = replace(active, sweep=replace(active.sweep, urgency_max=999_999))
    runtime = compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=0,
        learning_runtime=_learning_runtime(tmp_path, malformed),
    )
    try:
        assert (
            runtime.frontier_runner.sweep_policy.urgency_policy_version
            == PURE_ID_URGENCY_POLICY_VERSION
        )
    finally:
        runtime.close()


def test_execution_without_coordinator_learning_uses_pure_id(
    tmp_path: Path,
) -> None:
    layout, _repository, exports = _storage_graph(tmp_path)
    sources = _sources(layout, exports)
    runtime = compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=0,
    )
    try:
        assert runtime.learning_runtime is None
        assert (
            runtime.frontier_runner.sweep_policy.urgency_policy_version
            == PURE_ID_URGENCY_POLICY_VERSION
        )
    finally:
        runtime.close()
