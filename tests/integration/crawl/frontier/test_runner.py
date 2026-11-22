from __future__ import annotations

from collections.abc import Iterator
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import Engine, literal, select
from sqlalchemy.orm import Session, sessionmaker

from site_package_sdk import ProcessUrlResult

from aichiver.crawl.frontier.runner import FrontierRunner
from aichiver.crawl.frontier.state import SWEEP_START_CURSOR, FrontierSweepPolicy, Lane
from aichiver.db.enums import GetUrlErrorKind, UrlKind
from aichiver.db.models import ApexDomain, FullDomain, GetUrl, GetUrlState, SiteAiPackage, SweepState
from aichiver.integer_limits import SIGNED_INT32_MIN
from aichiver.packages.contracts import PackageCallTimedOut, PackageSettlementFailed
from aichiver.time import decode_project_second, encode_project_second
from aichiver.url_identity import path_digest
from tests.helpers.crawl import HeldLeadership


class _Runtime:
    def __init__(self, result=None, *, failure=None, during_call=None, http_status=None):
        self.result = result or ProcessUrlResult.completed()
        self.failure = failure
        self.during_call = during_call
        self.http_status = http_status
        self.requests = []

    def call(self, package_id, entry, function_name, kwargs, *, url, observations, timeout=None, deadline_monotonic=None):
        assert entry == "router" and function_name == "process_url"
        observations.http_status = self.http_status
        self.requests.append(kwargs["request"])
        if self.during_call is not None:
            self.during_call(kwargs["request"])
        if self.failure is not None:
            raise self.failure
        return self.result


def _runner(db, *, runtime=None, **kwargs):
    return FrontierRunner(
        package_runtime=runtime or _Runtime(),
        session_factory=sessionmaker(db.get_bind(), expire_on_commit=False),
        **{"leadership": HeldLeadership(), **kwargs},
    )


def _adaptive_policy(*, version: str, threshold: int) -> FrontierSweepPolicy:
    return FrontierSweepPolicy(
        urgency_policy_state=json.dumps({"profile": version}, separators=(",", ":")),
        threshold_initial=threshold,
        fetch_urgency=lambda facts: facts.score,
        next_threshold=lambda stats: stats.threshold_round,
    )


@pytest.fixture(autouse=True)
def no_automatic_authoring(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "aichiver.authoring.store.AuthoringJobRepository.maybe_create_automatic", lambda self, apex: None,
    )


@pytest.fixture()
def db(postgres_database_engine: Engine) -> Iterator[Session]:
    with Session(postgres_database_engine) as session:
        session.add(SiteAiPackage(id=0))
        session.commit()
        yield session


def _add_url(db: Session, *, apex_hostname: str, path: str, url_id: int | None = None) -> GetUrl:
    apex = ApexDomain(apex_hostname=apex_hostname, site_ai_package_id=0)
    db.add(apex)
    db.flush()
    domain = FullDomain(apex_domain_id=apex.id, subdomain=None)
    db.add(domain)
    db.flush()
    url = GetUrl(id=url_id, full_domain_id=domain.id, is_https=True, path_digest=path_digest(path), path=path)
    db.add(url)
    db.flush()
    db.add(GetUrlState(url_id=url.id))
    db.commit()
    return url


def _state(db: Session, url_id: int) -> GetUrlState:
    return db.get(GetUrlState, url_id, populate_existing=True)


def _durable_cursor(db: Session) -> int:
    return db.get(SweepState, 1, populate_existing=True).cursor


def test_selection_is_url_id_ordered(db: Session) -> None:
    first = _add_url(db, apex_hostname="first.example", path="/one")
    second = _add_url(db, apex_hostname="second.example", path="/two")
    runner = _runner(db, min_sweep_interval_seconds=3_600)

    assert first.id == 0
    assert runner.reserve_next(db).url_id == first.id
    assert runner.reserve_next(db).url_id == second.id


def test_selection_excludes_inactive_package(db: Session) -> None:
    url = _add_url(db, apex_hostname="inactive.example", path="/one")
    db.get(SiteAiPackage, 0).runtime_paused = True
    db.commit()
    runner = _runner(db, min_sweep_interval_seconds=3_600)

    assert runner.reserve_next(db) is None
    assert runner.status()["safe_cursor"] == url.id


def test_revoked_discovery_cannot_bypass_admission_via_first_fetch(db: Session) -> None:
    url = _add_url(db, apex_hostname="revoked.example", path="/download")
    state = _state(db, url.id)
    state.admitted = False
    assert state.last_fetch_attempted_at is None
    db.commit()
    runner = _runner(db, min_sweep_interval_seconds=3_600)
    assert runner.reserve_next(db) is None
    assert runner.status()["safe_cursor"] == url.id


@pytest.mark.parametrize("kind,epistemic", [("page", 100), ("resource", 0), ("attachment", 0)])
def test_only_pages_receive_sweep_epistemic_bonus(db: Session, kind, epistemic) -> None:
    url = _add_url(db, apex_hostname="kinds.example", path="/item")
    state = _state(db, url.id)
    state.response_kind = kind
    state.last_fetch_attempted_at = decode_project_second(1)
    state.last_processing_attempted_at = decode_project_second(1)
    state.processing_completed_count = 1
    state.epistemic = 100
    db.commit()
    seen = []
    policy = FrontierSweepPolicy(
        urgency_policy_state='{"test":"types"}', threshold_initial=10,
        fetch_urgency=lambda facts: seen.append(facts.epistemic) or 100,
        next_threshold=lambda stats: stats.threshold_round,
    )
    runner = _runner(db, sweep_policy=policy, min_sweep_interval_seconds=3_600)
    assert runner.reserve_next(db).url_id == url.id
    assert seen == [epistemic]


@pytest.mark.parametrize(("outcome", "http_status", "expected_successes"), [
    ("completed", 200, 1), ("completed", None, 0), ("completed", 404, 0), ("skipped", 200, 0),
])
def test_settled_outcome_writes_processing_facts(
    db: Session, outcome: str, http_status: int | None, expected_successes: int,
) -> None:
    url = _add_url(db, apex_hostname="settled.example", path="/one")
    state = _state(db, url.id)
    state.processing_consecutive_failures = 3
    db.commit()
    result = ProcessUrlResult.completed() if outcome == "completed" else ProcessUrlResult.skipped("not-html")
    runner = _runner(
        db, runtime=_Runtime(result, http_status=http_status), flush_every=1, min_sweep_interval_seconds=3_600,
    )

    payload = runner.run_next(db)

    assert payload["status"] == outcome
    state = _state(db, url.id)
    assert state.last_processing_attempted_at is not None
    assert state.processing_consecutive_failures == 0
    assert state.last_processing_error_kind is None
    assert state.processing_completed_count == (outcome == "completed")
    success_count = db.scalar(select(ApexDomain.success_count).where(ApexDomain.apex_hostname == "settled.example"))
    assert success_count == expected_successes
    assert _durable_cursor(db) == url.id


def test_package_failure_records_one_failed_attempt(db: Session) -> None:
    url = _add_url(db, apex_hostname="failed.example", path="/one")
    runner = _runner(db, runtime=_Runtime(failure=ValueError("bad page")), min_sweep_interval_seconds=3_600)

    payload = runner.run_next(db)

    assert payload == {"url_id": url.id, "status": "failed", "error": "ValueError: bad page"}
    state = _state(db, url.id)
    assert state.last_processing_error_kind == GetUrlErrorKind.VALIDATION_ERROR
    assert state.processing_consecutive_failures == 1


@pytest.mark.parametrize("result,error", [
    (None, "TypeError: process_url must return ProcessUrlResult"),
    (ProcessUrlResult.completed("invalid capture"), "AttributeError:"),
])
def test_malformed_result_settles_once_and_releases_the_selection(db: Session, result, error) -> None:
    url = _add_url(db, apex_hostname="malformed.example", path="/one")
    runner = _runner(
        db, runtime=SimpleNamespace(call=lambda *args, **kwargs: result),
        min_sweep_interval_seconds=3_600,
    )

    outcome = runner.run_next(db)

    assert outcome["status"] == "failed" and outcome["error"].startswith(error)
    state = _state(db, url.id)
    assert state.last_processing_error_kind == GetUrlErrorKind.RUNTIME_ERROR
    assert state.processing_consecutive_failures == 1
    assert state.processing_completed_count == 0
    assert db.scalar(select(ApexDomain.failure_count)) == 1
    assert all(runner.status()[lane]["in_flight_count"] == 0 for lane in ("new_lane", "recrawl_lane"))
    assert runner.reserve_next(db) is None
    assert db.scalar(select(ApexDomain.failure_count)) == 1


def test_handled_failure_records_processing_failure_without_success(db: Session) -> None:
    url = _add_url(db, apex_hostname="handled.example", path="/one")
    runner = _runner(db, runtime=_Runtime(ProcessUrlResult.failed("network_error")))

    payload = runner.run_next(db)

    assert payload == {"url_id": url.id, "status": "failed", "error_kind": "network_error"}
    state = _state(db, url.id)
    assert state.last_processing_error_kind == GetUrlErrorKind.NETWORK_ERROR
    assert state.processing_consecutive_failures == 1
    assert state.processing_completed_count == 0
    apex = db.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == "handled.example"))
    assert (apex.failure_count, apex.success_count) == (1, 0)


def test_durable_failure_receipt_is_not_counted_again_by_frontier(db: Session) -> None:
    url = _add_url(db, apex_hostname="receipt.example", path="/one")
    sessions = sessionmaker(db.get_bind())

    class RuntimeWithReceipt(_Runtime):
        def call(self, *args, observations, **kwargs):
            with sessions.begin() as other:
                apex = other.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == "receipt.example"))
                apex.failure_count += 1
            observations.failure_count_owned = True
            return ProcessUrlResult.failed("network_error")

    result = _runner(db, runtime=RuntimeWithReceipt()).run_next(db)

    assert result["status"] == "failed"
    assert _state(db, url.id).processing_consecutive_failures == 1
    assert db.scalar(select(ApexDomain.failure_count).where(ApexDomain.apex_hostname == "receipt.example")) == 1


def test_receipt_settlement_failure_does_not_invent_a_processing_result(db: Session) -> None:
    url = _add_url(db, apex_hostname="settlement.example", path="/one")
    runner = _runner(db, runtime=_Runtime(failure=PackageSettlementFailed("receipt commit uncertain")))
    result = runner.run_next(db)
    assert result["status"] == "settlement_failed"
    assert _state(db, url.id).last_processing_attempted_at is None
    apex = db.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == "settlement.example"))
    assert (apex.failure_count, apex.success_count) == (0, 0)


@pytest.mark.parametrize("failure,result", [
    (None, ProcessUrlResult.deferred("rate_limited", retry_after_seconds=30)),
    (PackageCallTimedOut("deadline"), None),
])
def test_deferred_and_interrupted_calls_record_no_processing_attempt(db: Session, failure, result) -> None:
    url = _add_url(db, apex_hostname="deferred.example", path="/one")
    runner = _runner(db, runtime=_Runtime(result, failure=failure), min_sweep_interval_seconds=3_600)

    payload = runner.run_next(db)

    assert payload["status"] == ("deferred" if failure is None else "cancelled")
    assert _state(db, url.id).last_processing_attempted_at is None
    assert all(runner.status()[lane]["in_flight_count"] == runner.status()[lane]["queue_size"] == 0 for lane in ("new_lane", "recrawl_lane"))


@pytest.mark.parametrize("started", [False, True])
def test_deadline_counts_failure_only_after_execution_started(db: Session, started: bool) -> None:
    url = _add_url(db, apex_hostname="timeout.example", path="/one")

    def expire(*args, observations, **kwargs):
        observations.started = started
        raise PackageCallTimedOut("deadline expired")

    result = _runner(db, runtime=SimpleNamespace(call=expire)).run_next(db)
    assert result["status"] == ("failed" if started else "cancelled")
    state = _state(db, url.id)
    assert (state.last_processing_attempted_at is not None) is started
    assert state.processing_consecutive_failures == int(started)
    assert db.scalar(select(ApexDomain.failure_count)) == int(started)


def test_another_processing_observation_does_not_discard_a_confirmed_completion(db: Session) -> None:
    url = _add_url(db, apex_hostname="changed.example", path="/one")
    other = sessionmaker(db.get_bind())

    def operator_retry(_request) -> None:
        with other() as session:
            session.get(GetUrlState, url.id).last_processing_attempted_at = decode_project_second(5)
            session.commit()

    runner = _runner(db, runtime=_Runtime(during_call=operator_retry), min_sweep_interval_seconds=3_600)

    payload = runner.run_next(db)

    assert payload["status"] == "completed"
    assert _state(db, url.id).last_processing_attempted_at > decode_project_second(5)
    assert _state(db, url.id).processing_completed_count == 1
    assert runner.reserve_next(db) is None


def test_prioritize_accepts_only_eligible_urls(db: Session) -> None:
    url = _add_url(db, apex_hostname="priority.example", path="/one")
    suppressed = _add_url(db, apex_hostname="suppressed.example", path="/two")
    _state(db, suppressed.id).suppression_reason = "operator"
    unadmitted = _add_url(db, apex_hostname="unadmitted.example", path="/page")
    _state(db, unadmitted.id).admitted = False
    db.commit()
    runner = _runner(db, min_sweep_interval_seconds=3_600)

    assert runner.prioritize(suppressed.id) is False
    assert runner.prioritize(unadmitted.id) is False
    assert runner.prioritize(url.id) is True
    assert runner.reserve_next(db).url_id == url.id
    assert runner.prioritize(url.id) is False  # already in flight


def test_fresh_singleton_persists_all_round_facts(db: Session) -> None:
    first = _add_url(db, apex_hostname="fresh-first.example", path="/one")
    second = _add_url(db, apex_hostname="fresh-second.example", path="/two")
    policy = _adaptive_policy(version="adaptive-integration-fresh-v1", threshold=0)
    runner = _runner(db, sweep_policy=policy, min_sweep_interval_seconds=3_600)

    assert runner.reserve_next(db).url_id == first.id

    row = db.get(SweepState, 1, populate_existing=True)
    # No URL was processed yet, so the recrawl lane is scanned through its tail at once.
    assert (row.cursor, row.fixed_tail) == (second.id, second.id)
    assert row.urgency_policy_state == policy.urgency_policy_state
    assert encode_project_second(row.sweep_started_at) == runner.status()["sweep_started_at"]
    assert runner.status()["recovered_round"] is False


def test_same_policy_restart_reuses_the_durable_round(db: Session) -> None:
    first = _add_url(db, apex_hostname="restart-first.example", path="/one")
    version = "adaptive-integration-restart-v1"
    assert _runner(db, sweep_policy=_adaptive_policy(version=version, threshold=0)).reserve_next(db) is not None
    stored = db.get(SweepState, 1, populate_existing=True)
    started_at, fixed_tail = stored.sweep_started_at, stored.fixed_tail

    _add_url(db, apex_hostname="restart-later.example", path="/two")
    restarted = _runner(db, sweep_policy=_adaptive_policy(version=version, threshold=7), min_sweep_interval_seconds=3_600)

    assert restarted.reserve_next(db).url_id == first.id
    status = restarted.status()
    assert status["recovered_round"] is True
    assert (status["fixed_tail"], status["threshold_round"]) == (fixed_tail, 0)
    assert db.get(SweepState, 1, populate_existing=True).sweep_started_at == started_at


def test_incompatible_policy_starts_a_new_round(db: Session) -> None:
    first = _add_url(db, apex_hostname="policy-first.example", path="/one")
    assert _runner(db, sweep_policy=_adaptive_policy(version="policy-v1", threshold=0)).reserve_next(db) is not None
    old_started_at = encode_project_second(db.get(SweepState, 1, populate_existing=True).sweep_started_at)
    later = _add_url(db, apex_hostname="policy-later.example", path="/two")
    replacement = _adaptive_policy(version="policy-v2", threshold=0)

    restarted = _runner(db, sweep_policy=replacement, min_sweep_interval_seconds=3_600)

    assert restarted.reserve_next(db).url_id == first.id
    status = restarted.status()
    assert status["recovered_round"] is False
    assert status["sweep_started_at"] > old_started_at
    assert status["fixed_tail"] == later.id
    assert db.get(SweepState, 1, populate_existing=True).urgency_policy_state == replacement.urgency_policy_state


def test_soft_skip_mutates_no_url_fact(db: Session) -> None:
    url = _add_url(db, apex_hostname="soft-skip.example", path="/one")
    state = _state(db, url.id)
    state.score = 10
    state.last_processing_attempted_at = decode_project_second(1)
    db.commit()
    runner = _runner(db, sweep_policy=_adaptive_policy(version="soft-skip-v1", threshold=50), min_sweep_interval_seconds=3_600)

    assert runner.reserve_next(db) is None

    assert _state(db, url.id).last_processing_attempted_at == decode_project_second(1)
    status = runner.status()
    assert status["durable_cursor"] == url.id
    assert (status["considered_count"], status["selected_count"]) == (1, 0)


def test_new_urls_bypass_the_fixed_tail_while_recrawls_wait_for_the_next_round(db: Session, monkeypatch) -> None:
    # Both completions must precede the next round, even across a wall-clock tick.
    for module in ("aichiver.crawl.processing", "aichiver.crawl.frontier.runner"):
        monkeypatch.setattr(f"{module}.DATABASE_PROJECT_SECOND", literal(100))
    old = _add_url(db, apex_hostname="tail-old.example", path="/one")
    runner = _runner(db, flush_every=1, min_sweep_interval_seconds=3_600, new_lane_restart_seconds=0.0)
    assert runner.execute(db, runner.reserve_next(db))["status"] == "completed"
    later = _add_url(db, apex_hostname="tail-new.example", path="/two")

    selection = runner.reserve_next(db)
    assert (selection.url_id, selection.lane) == (later.id, Lane.NEW)
    assert runner.execute(db, selection)["status"] == "completed"
    assert runner.reserve_next(db) is None
    assert runner.status()["fixed_tail"] == old.id

    restarted = _runner(db, min_sweep_interval_seconds=0)
    assert restarted.reserve_next(db) is None  # the exhausted round rolls over
    assert restarted.status()["fixed_tail"] == later.id
    assert [restarted.reserve_next(db).url_id for _ in range(2)] == [old.id, later.id]


def test_blacklist_excludes_existing_urls_without_mutating_them(db: Session) -> None:
    from aichiver.db.models import ApexBlacklistEntry
    blocked = _add_url(db, apex_hostname='blocked.com', path='/one')
    allowed = _add_url(db, apex_hostname='allowed.com', path='/two')
    apex = db.scalar(select(ApexDomain).where(ApexDomain.apex_hostname == 'blocked.com'))
    db.add(ApexBlacklistEntry(apex_domain_id=apex.id))
    db.commit()
    runner = _runner(db)
    assert runner.reserve_next(db).url_id == allowed.id
    assert _state(db, blocked.id).last_processing_attempted_at is None
    assert _state(db, blocked.id).suppression_reason is None


def test_recrawl_covers_non_positive_ids_and_resumes_from_a_negative_cursor(db: Session) -> None:
    for url_id in (SIGNED_INT32_MIN, -5, 0, 3):
        _add_url(db, apex_hostname=f"id{url_id}.example", path="/", url_id=url_id)
        _state(db, url_id).last_processing_attempted_at = decode_project_second(1)
    db.commit()
    runner = _runner(db, batch_size=2, flush_every=1, min_sweep_interval_seconds=3_600)

    for url_id, persisted in ((SIGNED_INT32_MIN, -6), (-5, -5)):
        selection = runner.reserve_next(db)
        assert (selection.url_id, selection.lane) == (url_id, Lane.RECRAWL)
        assert runner.execute(db, selection)["status"] == "completed"
        assert _durable_cursor(db) == persisted

    # Reopen the settled lowest URL: only the durable cursor keeps it out of the resumed round.
    _state(db, SIGNED_INT32_MIN).last_processing_attempted_at = decode_project_second(1)
    db.commit()
    restarted = _runner(db, batch_size=2, flush_every=1, min_sweep_interval_seconds=3_600)
    for url_id, persisted in ((0, 2), (3, 3)):
        selection = restarted.reserve_next(db)
        assert selection.url_id == url_id
        assert restarted.execute(db, selection)["status"] == "completed"
        assert _durable_cursor(db) == persisted


def test_empty_table_round_rests_at_the_sentinel(db: Session) -> None:
    runner = _runner(db, min_sweep_interval_seconds=3_600)

    assert runner.reserve_next(db) is None

    row = db.get(SweepState, 1, populate_existing=True)
    assert (row.cursor, row.fixed_tail) == (SWEEP_START_CURSOR, SWEEP_START_CURSOR)
