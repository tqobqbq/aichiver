"""PostgreSQL composition proofs for learning and adaptive frontier facts."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import time

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from aichiver.application.execution.frontier.runner import (
    FrontierCoordinationBlocked,
    FrontierRunner,
)
from aichiver.application.learning.label_authority import (
    PageLabelSource,
    page_label_source_code,
)
from aichiver.composition.coordinator_learning import CoordinatorLearningRuntime
from aichiver.db.enums import TopicPageLabel
from aichiver.db.models import (
    GetUrlState,
    SiteAiPackage,
    SweepState,
    TopicPageLabelRecord,
)
from aichiver.learning.discovery.policy import LearningMode, load_topic_learning_policy
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import ModelFamilies
from aichiver.learning.topic.features import (
    PAGE_FEATURE_SCHEMA_VERSION,
    PageFeatureVector,
    encode_page_feature_vector,
)
from aichiver.site_ai.extensions.frontier import (
    FrontierSweepPolicy,
    URGENCY_MAX,
)
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.worker import TrustedPackageWorker
from aichiver.storage.shared import find_get_url_by_identity, get_or_create_url
from aichiver.time import encode_project_second


_WORKER_TARGET = (
    "tests.helpers.postgres_learning_worker:dispatch_production_envelope"
)
_ACK_LOSS_WORKER_TARGET = (
    "tests.helpers.postgres_learning_worker:"
    "dispatch_commit_ack_loss_envelope"
)


def test_known_commit_transfers_real_persisted_discovery_then_trains(
    postgres_database_engine: Engine,
    postgres_session_factory: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_worker_package(postgres_database_engine, tmp_path, monkeypatch)
    source_url = "https://learning-proof.example/known-source"
    target_url = "https://learning-proof.example/known-target"
    source_id, = _seed_urls(postgres_session_factory, source_url)
    learning = _learning_runtime(tmp_path / "known-commit", capacity=2)
    runner = _runner(_worker(learning), learning=learning)

    with postgres_session_factory() as coordinator_db:
        source = runner.reserve_next(coordinator_db)
        assert source is not None and source.url_id == source_id
        assert runner.execute(coordinator_db, source)["status"] == "completed"

    lane = learning.fast_feedback_lane
    assert lane is not None
    assert lane.queued_count == lane.live_count == 1
    assert lane.lease_count == lane.committed_lease_count == 0
    assert learning.observation_snapshot()["fast_push_counts"] == {
        "accepted": 1,
        "duplicate": 0,
        "closed": 0,
    }
    with postgres_session_factory() as label_db:
        target = find_get_url_by_identity(label_db, target_url)
        assert target is not None
        target_id = int(target.id)
        state = label_db.get(GetUrlState, target_id)
        assert state is not None and state.processing_completed_count == 0
        _add_human_label(label_db, target_id)
        label_db.commit()

    assert learning.families is not None
    assert learning.families.html_link_direct.update_counter == 0
    with postgres_session_factory() as coordinator_db:
        target = runner.reserve_next(coordinator_db)
        assert target is not None and target.url_id == target_id
        assert target_id > int(runner.runtime_frontier_queue_status()["fixed_tail"])
        target_result = runner.execute(coordinator_db, target)
        assert target_result["status"] == "completed", target_result

    assert learning.families.html_link_direct.update_counter == 1
    snapshot = learning.observation_snapshot()
    assert snapshot["direct_updates"] == 1
    assert snapshot["fast_lane_live_count"] == 0
    assert lane.release_counts()["completed_direct_only"] == 1
    with postgres_session_factory() as readback:
        target_state = readback.get(GetUrlState, target_id)
        assert target_state is not None
        assert target_state.processing_completed_count == 1
        assert target_state.last_processing_success_at is not None


def test_root_rollback_cancels_reservation_and_rolls_back_shared_persist(
    postgres_database_engine: Engine,
    postgres_session_factory: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_worker_package(postgres_database_engine, tmp_path, monkeypatch)
    source_url = "https://learning-proof.example/rollback-source"
    target_url = "https://learning-proof.example/rollback-target"
    source_id, = _seed_urls(postgres_session_factory, source_url)
    learning = _learning_runtime(tmp_path / "rollback", capacity=1)
    runner = _runner(_worker(learning), learning=learning)

    with postgres_session_factory() as coordinator_db:
        source = runner.reserve_next(coordinator_db)
        assert source is not None and source.url_id == source_id
        result = runner.execute(coordinator_db, source)

    assert result["status"] == "failed"
    assert result["worker_dispatched"] is True
    assert "RuntimeError" in str(result["error"])
    lane = learning.fast_feedback_lane
    assert lane is not None
    assert lane.live_count == lane.lease_count == lane.queued_count == 0
    assert lane.release_counts()["route_cancelled"] == 1
    assert learning.observation_snapshot()["direct_updates"] == 0
    with postgres_session_factory() as readback:
        assert find_get_url_by_identity(readback, target_url) is None
        source_state = readback.get(GetUrlState, source_id)
        assert source_state is not None
        assert source_state.processing_completed_count == 0
        assert source_state.processing_consecutive_failures == 1


def test_commit_ack_loss_recovers_durable_success_without_learning_feedback(
    postgres_database_engine: Engine,
    postgres_session_factory: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_worker_package(postgres_database_engine, tmp_path, monkeypatch)
    source_url = "https://learning-proof.example/unknown-source"
    target_url = "https://learning-proof.example/unknown-target"
    source_id, = _seed_urls(postgres_session_factory, source_url)
    learning = _learning_runtime(tmp_path / "commit-unknown", capacity=1)
    runner = _runner(
        _worker(learning, target=_ACK_LOSS_WORKER_TARGET),
        learning=learning,
    )

    with postgres_session_factory() as coordinator_db:
        source = runner.reserve_next(coordinator_db)
        assert source is not None and source.url_id == source_id
        result = runner.execute(coordinator_db, source)
        assert runner.reserve_next(coordinator_db, now_monotonic=0.0) is None

    assert result["status"] == "settled_after_recovery"
    assert result["worker_dispatched"] is True
    assert "ProcessUrlCommitOutcomeUnknown" in str(result["error"])
    lane = learning.fast_feedback_lane
    assert lane is not None
    assert lane.live_count == lane.lease_count == lane.queued_count == 0
    assert lane.release_counts()["route_cancelled"] == 1
    assert learning.observation_snapshot()["direct_updates"] == 0
    assert learning.families is not None
    assert learning.families.html_link_direct.update_counter == 0
    with postgres_session_factory() as readback:
        target = find_get_url_by_identity(readback, target_url)
        assert target is not None
        target_state = readback.get(GetUrlState, int(target.id))
        source_state = readback.get(GetUrlState, source_id)
        assert target_state is not None and source_state is not None
        assert target_state.processing_completed_count == 0
        assert source_state.processing_completed_count == 1
        assert source_state.last_processing_success_at is not None


def test_multi_session_out_of_order_cursor_rollover_and_version_cas(
    postgres_database_engine: Engine,
    postgres_session_factory: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    deployment = _install_worker_package(
        postgres_database_engine,
        tmp_path,
        monkeypatch,
    )
    slow_url = "https://cursor-proof.example/cursor-slow"
    fast_url = "https://cursor-proof.example/cursor-fast"
    slow_id, fast_id = _seed_urls(postgres_session_factory, slow_url, fast_url)
    policy_v1 = _sweep_policy("postgres-cas-v1")
    worker = _worker(None)
    runner = _runner(worker, sweep_policy=policy_v1, min_sweep_interval=0.0)
    stale = _runner(worker, sweep_policy=policy_v1, min_sweep_interval=0.0)

    with postgres_session_factory() as first_db:
        slow = runner.reserve_next(first_db, now_monotonic=1.0)
    with postgres_session_factory() as second_db:
        fast = runner.reserve_next(second_db, now_monotonic=1.0)
    with postgres_session_factory() as stale_db:
        stale_selection = stale.reserve_next(stale_db, now_monotonic=1.0)
    assert slow is not None and slow.url_id == slow_id
    assert fast is not None and fast.url_id == fast_id
    assert stale_selection is not None and stale_selection.url_id == slow_id
    original_round = runner.runtime_frontier_queue_status()
    assert original_round["fixed_tail"] == fast_id

    later_url = "https://cursor-proof.example/next-round"
    later_id, = _seed_urls(
        postgres_session_factory,
        later_url,
        ensure_package=False,
    )
    assert later_id > fast_id

    marker = deployment.layout.package_resources(0) / "cursor-slow-entered"
    release = deployment.layout.package_resources(0) / "cursor-slow-release"

    def execute(selection):
        with postgres_session_factory() as coordinator_db:
            return runner.execute(coordinator_db, selection)

    with ThreadPoolExecutor(max_workers=2) as pool:
        slow_future = pool.submit(execute, slow)
        _wait_for_path(marker)
        fast_future = pool.submit(execute, fast)
        fast_result = fast_future.result(timeout=20)
        assert fast_result["status"] == "completed", fast_result
        assert not slow_future.done()
        with postgres_session_factory() as readback:
            sweep = readback.get(SweepState, 1)
            assert sweep is not None and sweep.cursor == 0
        assert runner.runtime_frontier_queue_status()["safe_cursor"] == 0
        release.write_text("continue", encoding="ascii")
        slow_result = slow_future.result(timeout=20)
        assert slow_result["status"] == "completed", slow_result

    with postgres_session_factory() as readback:
        sweep = readback.get(SweepState, 1)
        assert sweep is not None and sweep.cursor == fast_id
    status = runner.runtime_frontier_queue_status()
    assert status["safe_cursor"] == status["durable_cursor"] == fast_id

    with postgres_session_factory() as rollover_db:
        assert runner.reserve_next(rollover_db, now_monotonic=2.0) is None
    rolled = runner.runtime_frontier_queue_status()
    assert rolled["fixed_tail"] == later_id
    assert rolled["urgency_policy_version"] == policy_v1.urgency_policy_version
    assert rolled["durable_cursor"] == 0

    policy_v2 = _sweep_policy("postgres-cas-v2")
    replacement = _runner(
        worker,
        sweep_policy=policy_v2,
        min_sweep_interval=0.0,
    )
    with postgres_session_factory() as replacement_db:
        assert replacement.reserve_next(replacement_db, now_monotonic=3.0) is not None
    replacement_status = replacement.runtime_frontier_queue_status()
    assert replacement_status["fixed_tail"] == later_id
    assert replacement_status["urgency_policy_version"] == (
        policy_v2.urgency_policy_version
    )

    with postgres_session_factory() as stale_db:
        with pytest.raises(
            FrontierCoordinationBlocked,
            match="durable frontier cursor changed unexpectedly",
        ):
            stale.execute(stale_db, stale_selection)

    with postgres_session_factory() as final_db:
        durable = final_db.get(SweepState, 1)
        assert durable is not None
        assert durable.cursor == 0
        assert durable.fixed_tail == later_id
        assert durable.urgency_policy_version == policy_v2.urgency_policy_version
        assert encode_project_second(durable.sweep_started_at) == (
            replacement_status["sweep_started_at"]
        )
    assert stale.runtime_frontier_queue_status()["coordination_blocked"] is True


class _Deployment:
    def __init__(self, layout: PackageLayout) -> None:
        self.layout = layout


def _install_worker_package(
    engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> _Deployment:
    project = tmp_path / "project"
    source = project / "scripts" / "site_packages" / "0"
    source.mkdir(parents=True)
    (source / "router.py").write_text(
        "from pathlib import Path\n"
        "import time\n"
        "from site_package_sdk import "
        "FeatureVector, HtmlLinkReference, ProcessUrlResult\n"
        "class Handler:\n"
        "    def can_admit_url(self, url):\n"
        "        return True\n"
        "    def process_url(self, ctx, request):\n"
        "        if request.url.endswith('-source'):\n"
        "            target = request.url[:-7] + '-target'\n"
        "            ctx.urls.submit_discovered_html((\n"
        "                HtmlLinkReference(target, FeatureVector((101, 211))),\n"
        "            ))\n"
        "            if request.url.endswith('/rollback-source'):\n"
        "                raise RuntimeError('rollback after discovery persist')\n"
        "            return ProcessUrlResult.completed()\n"
        "        if request.url.endswith('/cursor-slow'):\n"
        "            marker = ctx.resources / 'cursor-slow-entered'\n"
        "            release = ctx.resources / 'cursor-slow-release'\n"
        "            marker.write_text('ready', encoding='ascii')\n"
        "            deadline = time.monotonic() + 15.0\n"
        "            while not release.exists():\n"
        "                if time.monotonic() >= deadline:\n"
        "                    raise TimeoutError('cursor release was not published')\n"
        "                time.sleep(0.01)\n"
        "        if request.url.endswith('-target'):\n"
        "            prediction = ctx.learning.predict_page(FeatureVector((307,)))\n"
        "            observation = ctx.urls.stage_page_reward_observation(prediction)\n"
        "            reward = None if observation is None else observation.value\n"
        "            return ProcessUrlResult.completed(page_reward=reward)\n"
        "        return ProcessUrlResult.completed()\n"
        "HANDLER = Handler()\n"
        "def route(ctx, url):\n"
        "    return HANDLER\n",
        encoding="utf-8",
    )
    (source / "lifecycle.py").write_text(
        "def prepare(ctx):\n"
        "    return None\n"
        "def trial(ctx):\n"
        "    return None\n",
        encoding="utf-8",
    )
    layout = PackageLayout(
        state_root=tmp_path / "package-store",
        default_package_root=source,
        project_root=project,
    )
    layout.ensure_directories()

    username = engine.url.username
    if not username:
        raise AssertionError("PostgreSQL integration URL has no username")
    monkeypatch.setenv(
        "AICHIVER_DATABASE_URL",
        engine.url.render_as_string(hide_password=False),
    )
    monkeypatch.setenv("AICHIVER_DATABASE_OWNER_ROLE", username)
    monkeypatch.setenv("AICHIVER_TEST_PACKAGE_STORE_ROOT", str(layout.state_root))
    monkeypatch.setenv(
        "AICHIVER_TEST_PACKAGE_SOURCE_ROOT",
        str(layout.default_package_root),
    )
    monkeypatch.setenv("AICHIVER_TEST_PACKAGE_PROJECT_ROOT", str(project))
    monkeypatch.setenv(
        "AICHIVER_LOCAL_ARTIFACT_ROOT",
        str(tmp_path / "artifacts"),
    )
    return _Deployment(layout)


def _seed_urls(
    factory: sessionmaker[Session],
    *urls: str,
    ensure_package: bool = True,
) -> tuple[int, ...]:
    with factory() as db:
        if ensure_package:
            db.add(SiteAiPackage(id=0, is_active=True))
            db.flush()
        rows = tuple(get_or_create_url(db, url) for url in urls)
        db.commit()
        return tuple(int(row.id) for row in rows)


def _add_human_label(db: Session, url_id: int) -> None:
    vector = PageFeatureVector(
        schema_version=PAGE_FEATURE_SCHEMA_VERSION,
        indices=(3, 7),
        readable_char_count=120,
        token_count=24,
        truncated=False,
    )
    db.add(
        TopicPageLabelRecord(
            url_id=url_id,
            label=TopicPageLabel.STRONG,
            feature_blob=encode_page_feature_vector(vector),
            confidence=1.0,
            source_code=page_label_source_code(PageLabelSource.HUMAN),
            provider="postgres-integration",
            model=None,
            prompt_version="postgres-proof-v1",
            reason_codes_json=["authoritative-proof"],
            evidence_json=[],
        )
    )


def _learning_runtime(path: Path, *, capacity: int) -> CoordinatorLearningRuntime:
    base = load_topic_learning_policy()
    policy = replace(
        base,
        mode=LearningMode.TRAINING,
        fast_feedback=replace(
            base.fast_feedback,
            capacity=capacity,
            max_burst=1,
        ),
    )
    return CoordinatorLearningRuntime(
        policy=policy,
        checkpoint_store=FamilyCheckpointStore(path / "models.waft"),
        families=ModelFamilies.fresh(),
        checkpoint_every_updates=10_000,
    )


def _worker(
    learning: CoordinatorLearningRuntime | None,
    *,
    target: str = _WORKER_TARGET,
) -> TrustedPackageWorker:
    return TrustedPackageWorker(
        target=target,
        learning_handler=learning,
        timeout_seconds=20.0,
        worker_exit_grace_seconds=2.0,
        cleanup_grace_seconds=1.0,
    )


def _runner(
    worker: TrustedPackageWorker,
    *,
    learning: CoordinatorLearningRuntime | None = None,
    sweep_policy: FrontierSweepPolicy | None = None,
    min_sweep_interval: float = 3_600.0,
) -> FrontierRunner:
    return FrontierRunner(
        operation_executor=worker,
        rollover_fence=lambda _db: None,
        batch_size=16,
        flush_every=1,
        min_sweep_interval_seconds=min_sweep_interval,
        sweep_policy=sweep_policy,
        fast_feedback=learning,
    )


def _sweep_policy(version: str) -> FrontierSweepPolicy:
    return FrontierSweepPolicy(
        urgency_policy_version=version,
        threshold_initial=1,
        threshold_min=0,
        fetch_urgency=lambda _facts: URGENCY_MAX,
        next_threshold=lambda stats: stats.threshold_round,
    )


def _wait_for_path(path: Path) -> None:
    deadline = time.monotonic() + 15.0
    while not path.is_file():
        if time.monotonic() >= deadline:
            raise AssertionError(f"worker marker was not published: {path.name}")
        time.sleep(0.01)
