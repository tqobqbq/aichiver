from __future__ import annotations

from collections.abc import Iterator, Mapping
from types import SimpleNamespace

import pytest

from sqlalchemy import Engine

from sqlalchemy.orm import Session

from site_package_sdk import ProcessUrlResult

from aichiver.application.execution.frontier.runner import FrontierRunner

from aichiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    SiteAiPackage,
    SweepState,
)

from aichiver.site_ai.extensions.frontier import FrontierSweepPolicy
from aichiver.site_ai.runtime.protocol.codec import encode_operation_result

from aichiver.time import decode_project_second, encode_project_second
from aichiver.url_identity import path_digest


class _Worker:
    def __init__(
        self,
        result: ProcessUrlResult | None = None,
        *,
        failure: Exception | None = None,
    ) -> None:
        self.result = result or ProcessUrlResult.completed()
        self.failure = failure
        self.envelopes: list[Mapping[str, object]] = []

    def execute(self, envelope: Mapping[str, object]) -> object:
        self.envelopes.append(envelope)
        if self.failure is not None:
            raise self.failure
        return SimpleNamespace(
            public_result=encode_operation_result(self.result),
            known_commit=self.result.outcome != "deferred",
            page_reward_observation=None,
            discoveries=(),
            summaries=(),
            summaries_complete=True,
        )


def _noop_rollover_fence(_session: Session) -> None:
    return None


def _adaptive_policy(
    *,
    version: str,
    threshold: int,
) -> FrontierSweepPolicy:
    return FrontierSweepPolicy(
        urgency_policy_version=version,
        threshold_initial=threshold,
        threshold_min=0,
        fetch_urgency=lambda facts: facts.score,
        next_threshold=lambda stats: stats.threshold_round,
    )


@pytest.fixture()
def db(postgres_database_engine: Engine) -> Iterator[Session]:
    with Session(postgres_database_engine) as session:
        session.add(SiteAiPackage(id=0, is_active=True))
        session.commit()
        yield session


def _add_url(
    db: Session,
    *,
    apex_hostname: str,
    path: str,
) -> GetUrl:
    apex = ApexDomain(
        apex_hostname=apex_hostname,
        site_ai_package_id=0,
        site_ai_package_waiting=False,
    )
    db.add(apex)
    db.flush()
    domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(domain)
    db.flush()
    url = GetUrl(
        full_domain_id=domain.id,
        is_https=True,
        path_digest=path_digest(path),
        path=path,
    )
    db.add(url)
    db.flush()
    db.add(GetUrlState(url_id=url.id))
    db.commit()
    return url


def test_postgres_selection_is_url_id_ordered(db: Session) -> None:
    first = _add_url(db, apex_hostname="first.example", path="/one")
    second = _add_url(db, apex_hostname="second.example", path="/two")
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        batch_size=10,
        flush_every=100,
        min_sweep_interval_seconds=3_600,
    )

    selection_one = runner.reserve_next(db)
    selection_two = runner.reserve_next(db)

    assert selection_one is not None and selection_one.url_id == first.id
    assert selection_two is not None and selection_two.url_id == second.id
    assert selection_one.url_id < selection_two.url_id


def test_postgres_selection_excludes_inactive_package(db: Session) -> None:
    url = _add_url(db, apex_hostname="inactive.example", path="/one")
    package = db.get(SiteAiPackage, 0)
    assert package is not None
    package.is_active = False
    db.commit()
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        min_sweep_interval_seconds=3_600,
    )

    assert runner.reserve_next(db) is None
    assert url.id <= int(runner.runtime_frontier_queue_status()["safe_cursor"])


def test_postgres_fresh_singleton_persists_all_round_facts(db: Session) -> None:
    first = _add_url(db, apex_hostname="fresh-first.example", path="/one")
    second = _add_url(db, apex_hostname="fresh-second.example", path="/two")
    policy = _adaptive_policy(
        version="adaptive-integration-fresh-v1",
        threshold=431_000,
    )
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        sweep_policy=policy,
        min_sweep_interval_seconds=3_600,
    )

    selection = runner.reserve_next(db, now_monotonic=10.0)

    assert selection is not None and selection.url_id == first.id
    row = db.get(SweepState, 1, populate_existing=True)
    assert row is not None
    assert row.cursor == 0
    assert row.fixed_tail == second.id
    assert row.threshold_round == policy.threshold_initial
    assert row.urgency_policy_version == policy.urgency_policy_version
    status = runner.runtime_frontier_queue_status()
    assert encode_project_second(row.sweep_started_at) == status["sweep_started_at"]
    assert status["recovered_round"] is False


def test_postgres_same_version_restart_reuses_durable_round(db: Session) -> None:
    first = _add_url(db, apex_hostname="restart-first.example", path="/one")
    version = "adaptive-integration-restart-v1"
    initial_policy = _adaptive_policy(version=version, threshold=271_000)
    initial_runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        sweep_policy=initial_policy,
        min_sweep_interval_seconds=3_600,
    )
    assert initial_runner.reserve_next(db, now_monotonic=10.0) is not None
    stored = db.get(SweepState, 1, populate_existing=True)
    assert stored is not None
    stored_started_at = stored.sweep_started_at
    stored_fixed_tail = stored.fixed_tail

    later = _add_url(db, apex_hostname="restart-later.example", path="/two")
    fences: list[Session] = []
    restarted = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=fences.append,
        sweep_policy=_adaptive_policy(version=version, threshold=999_000),
        min_sweep_interval_seconds=3_600,
    )

    selection = restarted.reserve_next(db, now_monotonic=20.0)

    assert selection is not None and selection.url_id == first.id
    assert later.id > stored_fixed_tail
    assert fences == []
    status = restarted.runtime_frontier_queue_status()
    assert status["recovered_round"] is True
    assert status["fixed_tail"] == stored_fixed_tail == first.id
    assert status["threshold_round"] == initial_policy.threshold_initial
    assert status["urgency_policy_version"] == version
    recovered = db.get(SweepState, 1, populate_existing=True)
    assert recovered is not None
    assert recovered.sweep_started_at == stored_started_at
    assert recovered.fixed_tail == stored_fixed_tail
    assert recovered.threshold_round == initial_policy.threshold_initial
    assert recovered.urgency_policy_version == version


def test_postgres_soft_skip_does_not_mutate_url_attempt_or_suppression(
    db: Session,
) -> None:
    url = _add_url(db, apex_hostname="soft-skip.example", path="/one")
    baseline = decode_project_second(1)
    state = db.get(GetUrlState, url.id)
    assert state is not None
    state.score = 10
    state.processing_completed_count = 3
    state.last_processing_attempted_at = baseline
    state.last_fetch_attempted_at = baseline
    db.commit()
    policy = _adaptive_policy(
        version="adaptive-integration-soft-skip-v1",
        threshold=50,
    )
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        sweep_policy=policy,
        min_sweep_interval_seconds=3_600,
    )

    assert runner.reserve_next(db, now_monotonic=0.0) is None

    unchanged = db.get(GetUrlState, url.id, populate_existing=True)
    assert unchanged is not None
    assert unchanged.last_processing_attempted_at == baseline
    assert unchanged.last_fetch_attempted_at == baseline
    assert unchanged.suppression_reason is None
    status = runner.runtime_frontier_queue_status()
    assert status["safe_cursor"] == url.id
    assert status["durable_cursor"] == url.id
    assert status["ordinary_considered_count"] == 1
    assert status["ordinary_selected_count"] == 0


def test_postgres_url_above_fixed_tail_waits_for_next_round(db: Session) -> None:
    old = _add_url(db, apex_hostname="fixed-tail-old.example", path="/one")
    old_state = db.get(GetUrlState, old.id)
    assert old_state is not None
    old_state.score = 1
    old_state.last_processing_attempted_at = decode_project_second(1)
    db.commit()
    policy = _adaptive_policy(
        version="adaptive-integration-fixed-tail-v1",
        threshold=50,
    )
    runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        sweep_policy=policy,
        min_sweep_interval_seconds=100,
    )
    assert runner.reserve_next(db, now_monotonic=0.0) is None

    later = _add_url(db, apex_hostname="fixed-tail-new.example", path="/two")

    assert runner.reserve_next(db, now_monotonic=99.0) is None
    assert runner.runtime_frontier_queue_status()["fixed_tail"] == old.id
    stored = db.get(SweepState, 1, populate_existing=True)
    assert stored is not None and stored.fixed_tail == old.id

    assert runner.reserve_next(db, now_monotonic=100.0) is None
    assert runner.runtime_frontier_queue_status()["fixed_tail"] == later.id
    selection = runner.reserve_next(db, now_monotonic=100.0)
    assert selection is not None and selection.url_id == later.id


def test_postgres_incompatible_policy_starts_explicit_new_round(
    db: Session,
) -> None:
    first = _add_url(db, apex_hostname="policy-first.example", path="/one")
    original = _adaptive_policy(
        version="adaptive-integration-policy-v1",
        threshold=180_000,
    )
    original_runner = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=_noop_rollover_fence,
        sweep_policy=original,
        min_sweep_interval_seconds=3_600,
    )
    assert original_runner.reserve_next(db, now_monotonic=0.0) is not None
    old_round = db.get(SweepState, 1, populate_existing=True)
    assert old_round is not None
    old_started_at = encode_project_second(old_round.sweep_started_at)

    later = _add_url(db, apex_hostname="policy-later.example", path="/two")
    replacement = _adaptive_policy(
        version="adaptive-integration-policy-v2",
        threshold=620_000,
    )
    fences: list[Session] = []
    restarted = FrontierRunner(
        operation_executor=_Worker(),
        rollover_fence=fences.append,
        sweep_policy=replacement,
        min_sweep_interval_seconds=3_600,
    )

    selection = restarted.reserve_next(db, now_monotonic=10.0)

    assert selection is not None and selection.url_id == first.id
    assert fences == [db]
    status = restarted.runtime_frontier_queue_status()
    assert status["recovered_round"] is False
    assert status["sweep_started_at"] > old_started_at
    assert status["fixed_tail"] == later.id
    assert status["threshold_round"] == replacement.threshold_initial
    assert status["urgency_policy_version"] == replacement.urgency_policy_version
    new_round = db.get(SweepState, 1, populate_existing=True)
    assert new_round is not None
    assert new_round.cursor == 0
    assert encode_project_second(new_round.sweep_started_at) > old_started_at
    assert new_round.fixed_tail == later.id
    assert new_round.threshold_round == replacement.threshold_initial
    assert new_round.urgency_policy_version == replacement.urgency_policy_version
