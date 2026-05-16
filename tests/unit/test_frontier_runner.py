from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from webarchiver.db.models import (
    ApexDomain,
    BranchYieldMetric,
    CrawlJob,
    FrontierAttempt,
    FrontierDecisionAudit,
    FrontierLease,
    FrontierLearningEvent,
    FullDomain,
    HostBudgetState,
    TopicFrontierState,
    Url,
)
from webarchiver.application.frontier import FrontierRunner, _DOMAIN_QUOTA_WINDOW
from webarchiver.application.script_execution import (
    ScriptExecutionResult,
    TrialBlockedResult,
    TrialCapturedResult,
    TrialExecutionError,
)
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION


def _query_with_rows(rows):
    query_mock = Mock()
    query_mock.join.return_value = query_mock
    query_mock.outerjoin.return_value = query_mock
    query_mock.filter.return_value = query_mock
    query_mock.order_by.return_value = query_mock
    query_mock.limit.return_value = query_mock
    query_mock.all.return_value = rows
    return query_mock


def _branch_yield_query_with_rows(rows):
    query_mock = _query_with_rows(rows)

    def filter_rows(*criteria):
        matched = list(rows)
        for criterion in criteria:
            right = getattr(criterion, "right", None)
            value = getattr(right, "value", None)
            left = str(getattr(criterion, "left", ""))
            if "scope_type" in left:
                matched = [row for row in matched if row.scope_type == value]
            if "scorer_version" in left:
                matched = [row for row in matched if row.scorer_version == value]
        return _branch_yield_query_with_rows(matched)

    query_mock.filter.side_effect = filter_rows
    return query_mock


def _hints(*, priority: int, should_render: bool, suppression: str | None = None, reason_tags: tuple[str, ...] = ("content",)):
    return SimpleNamespace(
        priority_hint=priority,
        should_render_hint=should_render,
        suppression_hint=suppression,
        reason_tags=reason_tags,
    )


def _runner_with_hints(hints):
    return FrontierRunner(evaluate_path_heuristics_fn=Mock(return_value=hints))


def _url(*, url_id: int, original_url: str, path: str, consecutive_failures: int = 0, last_attempted_at=None, last_success_at=None, last_capture_id=None, last_http_status=None, last_error_kind=None):
    return Url(
        id=url_id,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path=path,
        original_url=original_url,
        last_attempted_at=last_attempted_at,
        last_success_at=last_success_at,
        last_capture_id=last_capture_id,
        last_http_status=last_http_status,
        last_error_kind=last_error_kind,
        consecutive_failures=consecutive_failures,
    )


def _added_instance(db, model):
    for call in db.add.call_args_list:
        value = call.args[0]
        if isinstance(value, model):
            return value
    raise AssertionError(f"expected {model.__name__} to be added")


def test_run_next_returns_none_when_no_urls_exist() -> None:
    runner = FrontierRunner()
    db = Mock()
    db.query.return_value = _query_with_rows([])

    assert runner.run_next(db) is None


def test_run_next_selects_new_url_without_latest_state() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    result = runner.run_next(db)

    assert result["capture_id"] == 42
    assert runner.script_execution.execute_url.call_args.kwargs["url"] == "https://example.com/test"
    assert url.last_attempted_at is not None
    assert url.last_success_at is not None
    assert url.last_capture_id == 42


def test_run_next_records_success_decision_audit() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    result = runner.run_next(db)

    audit = _added_instance(db, FrontierDecisionAudit)
    assert isinstance(audit, FrontierDecisionAudit)
    assert audit.decision_kind == "run_next"
    assert audit.status == "captured"
    assert audit.reason == "selected"
    assert audit.selected_url_id == 1
    assert audit.selected_url == "https://example.com/test"
    assert audit.selected_status == "queued"
    assert audit.counts_json == {"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0}
    assert audit.decision_json["selected"]["frontier_id"] == 1
    assert audit.result_json["capture_id"] == 42
    assert audit.result_json["capture_kind"] == "get"
    assert result["capture_id"] == 42


def test_run_next_records_frontier_lease_lifecycle_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    result = runner.run_next(db)

    lease = _added_instance(db, FrontierLease)
    assert lease.url_id == 1
    assert lease.url == "https://example.com/test"
    assert lease.lease_token
    assert lease.status == "completed"
    assert lease.expires_at is not None
    assert lease.finished_at is not None
    assert lease.result_json["capture_id"] == 42
    assert result["capture_id"] == 42


def test_run_next_records_default_crawl_job_and_attempt_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False, reason_tags=("content", "topic-hit")))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    result = runner.run_next(db)

    job = _added_instance(db, CrawlJob)
    assert job.name == "default-frontier"
    assert job.status == "active"
    assert job.frontier_strategy == "single-topic-best-first"
    assert job.started_at is not None

    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.crawl_job_id == job.id
    assert attempt.url_id == 1
    assert attempt.status == "captured"
    assert attempt.selected_priority == 50
    assert attempt.selected_topic_score == 0
    assert attempt.selected_uncertainty_score == 100
    assert attempt.selected_frontier_status == "queued"
    assert attempt.decision_reason == "content,topic-hit"
    assert {
        key: attempt.host_budget_snapshot_json[key]
        for key in (
            "apex_domain_id",
            "apex_hostname",
            "status",
            "cooldown_until",
            "eligible_by_domain",
            "next_eligible_at",
        )
    } == {
        "apex_domain_id": 1,
        "apex_hostname": "example.com",
        "status": "active",
        "cooldown_until": None,
        "eligible_by_domain": True,
        "next_eligible_at": None,
    }
    assert attempt.result_json["capture_id"] == 42
    assert attempt.result_json["capture_kind"] == "get"
    assert attempt.finished_at is not None
    assert result["capture_id"] == 42


def test_create_pause_resume_and_finish_crawl_job_lifecycle() -> None:
    runner = FrontierRunner()
    db = Mock()

    created = runner.create_crawl_job(
        db,
        name="topic-run",
        topic="maria-sama",
        objective="find relevant pages",
        seed_urls=["https://example.com/start"],
    )

    assert created.name == "topic-run"
    assert created.status == "active"
    assert created.topic == "maria-sama"
    assert created.objective == "find relevant pages"
    assert created.seed_urls_json == ["https://example.com/start"]
    assert created.started_at is not None

    db.query.return_value.filter.return_value.one_or_none.return_value = created
    paused = runner.pause_crawl_job(db, created.id)
    assert paused is created
    assert created.status == "paused"
    assert created.paused_at is not None

    resumed = runner.resume_crawl_job(db, created.id)
    assert resumed is created
    assert created.status == "active"
    assert created.paused_at is None

    finished = runner.finish_crawl_job(db, created.id, stop_reason="operator")
    assert finished is created
    assert created.status == "finished"
    assert created.finished_at is not None
    assert created.stop_reason == "operator"


def test_run_next_rejects_paused_explicit_crawl_job() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    paused_job = CrawlJob(id=7, name="paused-run", status="paused")
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    job_query = Mock()
    job_query.filter.return_value.one_or_none.return_value = paused_job
    db.query.side_effect = [candidate_query, branch_yield_query, job_query]

    with pytest.raises(ValueError, match="not active"):
        runner.run_next(db, crawl_job_id=7)

    runner.script_execution.execute_url.assert_not_called()


def test_run_next_records_host_budget_state_snapshot_and_success_update() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner.run_next(db)

    budget = _added_instance(db, HostBudgetState)
    assert budget.apex_domain_id == 1
    assert budget.host_key == "example.com"
    assert budget.status == "active"
    assert budget.crawl_count == 1
    assert budget.recent_success_count == 1
    assert budget.recent_failure_count == 0
    assert budget.cooldown_until == apex.cooldown_until
    assert budget.last_success_at is not None
    assert budget.last_policy_update_source == "frontier_success"

    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.host_budget_snapshot_json["host_budget_state_id"] == budget.id
    assert attempt.host_budget_snapshot_json["allowed_concurrency"] == 1
    assert attempt.host_budget_snapshot_json["in_flight_count"] == 1


def test_run_next_blocks_host_when_budget_is_at_allowed_concurrency() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=1,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, budget_query]

    result = runner.run_next(db)

    assert result is None
    assert budget.in_flight_count == 1
    runner.script_execution.execute_url.assert_not_called()
    audit = _added_instance(db, FrontierDecisionAudit)
    assert audit.status == "no_eligible"
    assert audit.reason == "host_budget_concurrency"


def test_run_next_skips_full_host_budget_and_executes_next_eligible_host() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    full_apex = ApexDomain(id=1, apex_hostname="full.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    open_apex = ApexDomain(id=2, apex_hostname="open.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full_domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    open_domain = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    full_url = _url(url_id=1, original_url="https://full.example/test", path="/test")
    open_url = _url(url_id=2, original_url="https://open.example/test", path="/test")
    full_budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="full.example",
        status="active",
        in_flight_count=1,
        allowed_concurrency=1,
    )
    open_budget = HostBudgetState(
        id=6,
        apex_domain_id=2,
        host_key="open.example",
        status="active",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(full_url, full_domain, full_apex), (open_url, open_domain, open_apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    full_budget_query = Mock()
    full_budget_query.filter.return_value.one_or_none.return_value = full_budget
    open_budget_query = Mock()
    open_budget_query.filter.return_value.one_or_none.return_value = open_budget
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None
    db.query.side_effect = [candidate_query, branch_yield_query, full_budget_query, open_budget_query, job_query]
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    result = runner.run_next(db)

    assert result["capture_id"] == 42
    assert runner.script_execution.execute_url.call_args.kwargs["url"] == "https://open.example/test"
    assert full_budget.in_flight_count == 1
    assert open_budget.in_flight_count == 0


def test_run_next_increments_and_releases_host_budget_in_flight_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, job_query, budget_query]
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner.run_next(db)

    assert budget.in_flight_count == 0
    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.host_budget_snapshot_json["in_flight_count"] == 1


def test_run_next_releases_host_budget_in_flight_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, job_query, budget_query]
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner.run_next(db)

    assert budget.in_flight_count == 0


def test_run_next_releases_host_budget_in_flight_on_trial_terminal_outcomes() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=0,
        allowed_concurrency=1,
    )
    candidate_query = _query_with_rows([(url, full, apex)])
    branch_yield_query = _branch_yield_query_with_rows([])
    job_query = Mock()
    job_query.filter.return_value.order_by.return_value.one_or_none.return_value = None
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [candidate_query, branch_yield_query, job_query, budget_query]
    runner.script_execution.execute_url.return_value = TrialBlockedResult(
        package_id=5,
        trial_run_id=9,
        blocked_url_id=11,
        url="https://example.com/test",
    )

    result = runner.run_next(db)

    assert result["status"] == "blocked_trial_quota"
    assert budget.in_flight_count == 0


def test_run_next_records_unreviewed_frontier_learning_event_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner.run_next(db)

    event = _added_instance(db, FrontierLearningEvent)
    attempt = _added_instance(db, FrontierAttempt)
    budget = _added_instance(db, HostBudgetState)
    assert event.event_type == "frontier_attempt_success"
    assert event.source == "auto"
    assert event.reviewed is False
    assert event.url_id == 1
    assert event.frontier_attempt_id == attempt.id
    assert event.crawl_job_id == attempt.crawl_job_id
    assert event.host_budget_state_id == budget.id
    assert event.effective_at is not None
    assert event.before_json["host_budget"]["crawl_count"] == 0
    assert event.after_json["host_budget"]["crawl_count"] == 1
    assert event.evidence_json["result"]["capture_id"] == 42


def test_run_next_respects_domain_cooldown() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=10)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=future)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    result = runner.run_next(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()


def test_run_next_records_no_eligible_decision_audit() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=10)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=future)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    result = runner.run_next(db)

    audit = _added_instance(db, FrontierDecisionAudit)
    assert isinstance(audit, FrontierDecisionAudit)
    assert audit.decision_kind == "run_next"
    assert audit.status == "no_eligible"
    assert audit.reason == "no_eligible_candidates"
    assert audit.selected_url_id is None
    assert audit.counts_json == {"total": 1, "eligible": 0, "blocked": 1, "suppressed": 0}
    assert audit.result_json == {"status": "no_eligible", "reason": "no_eligible_candidates"}
    assert result is None


def test_run_next_does_not_claim_lease_when_no_candidate_is_eligible() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=10)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=future)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    result = runner.run_next(db)

    assert result is None
    assert not any(isinstance(call.args[0], FrontierLease) for call in db.add.call_args_list)
    assert not any(isinstance(call.args[0], FrontierAttempt) for call in db.add.call_args_list)


def test_run_next_marks_frontier_lease_failed_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner.run_next(db)

    lease = _added_instance(db, FrontierLease)
    assert lease.status == "failed"
    assert lease.finished_at is not None
    assert lease.result_json == {
        "status": "failed",
        "error_kind": "RuntimeError",
        "error": "Network error",
    }


def test_run_next_marks_frontier_attempt_failed_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner.run_next(db)

    attempt = _added_instance(db, FrontierAttempt)
    assert attempt.url_id == 1
    assert attempt.status == "failed"
    assert attempt.error_kind == "RuntimeError"
    assert attempt.error_message == "Network error"
    assert attempt.result_json == {
        "status": "failed",
        "error_kind": "RuntimeError",
        "error": "Network error",
    }
    assert attempt.finished_at is not None


def test_run_next_updates_host_budget_state_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner.run_next(db)

    budget = _added_instance(db, HostBudgetState)
    assert budget.crawl_count == 1
    assert budget.recent_success_count == 0
    assert budget.recent_failure_count == 1
    assert budget.cooldown_until == apex.cooldown_until
    assert budget.last_failure_at is not None
    assert budget.last_policy_update_source == "frontier_failure"


def test_run_next_records_unreviewed_frontier_learning_event_on_exception() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner.run_next(db)

    event = _added_instance(db, FrontierLearningEvent)
    assert event.event_type == "frontier_attempt_failure"
    assert event.source == "auto"
    assert event.reviewed is False
    assert event.evidence_json["result"]["error_kind"] == "RuntimeError"


def test_expire_stale_leases_marks_only_expired_claims() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    stale = FrontierLease(
        id=10,
        url_id=1,
        url="https://example.com/stale",
        lease_token="stale-token",
        status="claimed",
        expires_at=now - timedelta(seconds=1),
    )
    active = FrontierLease(
        id=11,
        url_id=2,
        url="https://example.com/active",
        lease_token="active-token",
        status="claimed",
        expires_at=now + timedelta(minutes=1),
    )
    completed = FrontierLease(
        id=12,
        url_id=3,
        url="https://example.com/completed",
        lease_token="completed-token",
        status="completed",
        expires_at=now - timedelta(minutes=2),
    )
    leases_query = Mock()
    leases_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = [stale]
    attempts_query = Mock()
    attempts_query.filter.return_value.all.return_value = []
    db.query.side_effect = [leases_query, attempts_query]

    expired = runner.expire_stale_leases(db, now=now, limit=50)

    assert expired == [stale]
    assert stale.status == "expired"
    assert stale.finished_at == now
    assert stale.result_json == {
        "status": "expired",
        "reason": "lease_expired",
        "expired_at": "2026-05-12T10:00:00+00:00",
    }
    assert active.status == "claimed"
    assert completed.status == "completed"
    db.commit.assert_called_once_with()


def test_expire_stale_leases_marks_matching_selected_attempts_expired() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    stale = FrontierLease(
        id=10,
        url_id=1,
        url="https://example.com/stale",
        lease_token="stale-token",
        status="claimed",
        expires_at=now - timedelta(seconds=1),
    )
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=1,
        frontier_lease_id=10,
        status="selected",
        host_budget_snapshot_json={"host_budget_state_id": 5},
    )
    leases_query = Mock()
    leases_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = [stale]
    attempts_query = Mock()
    attempts_query.filter.return_value.all.return_value = [attempt]
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = None
    db.query.side_effect = [leases_query, attempts_query, budget_query]

    runner.expire_stale_leases(db, now=now, limit=50)

    assert attempt.status == "expired"
    assert attempt.finished_at == now
    assert attempt.result_json == {
        "status": "expired",
        "reason": "lease_expired",
        "expired_at": "2026-05-12T10:00:00+00:00",
    }


def test_expire_stale_leases_releases_host_budget_in_flight_from_attempt_snapshot() -> None:
    runner = FrontierRunner()
    db = Mock()
    now = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    stale = FrontierLease(
        id=10,
        url_id=1,
        url="https://example.com/stale",
        lease_token="stale-token",
        status="claimed",
        expires_at=now - timedelta(seconds=1),
    )
    attempt = FrontierAttempt(
        id=20,
        crawl_job_id=1,
        url_id=1,
        frontier_lease_id=10,
        status="selected",
        host_budget_snapshot_json={"host_budget_state_id": 5},
    )
    budget = HostBudgetState(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        in_flight_count=1,
        allowed_concurrency=1,
    )
    leases_query = Mock()
    leases_query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = [stale]
    attempts_query = Mock()
    attempts_query.filter.return_value.all.return_value = [attempt]
    budget_query = Mock()
    budget_query.filter.return_value.one_or_none.return_value = budget
    db.query.side_effect = [leases_query, attempts_query, budget_query]

    runner.expire_stale_leases(db, now=now, limit=50)

    assert budget.in_flight_count == 0
    assert budget.last_policy_update_source == "lease_reclaim"


def test_run_next_updates_url_latest_state_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=1,
        original_url="https://example.com/retry-success",
        path="/retry-success",
        consecutive_failures=2,
        last_attempted_at=datetime.now(UTC),
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=150, capture_kind="get", script_id=1
    )

    runner.run_next(db)

    assert url.last_success_at is not None
    assert url.last_capture_id == 150
    assert url.last_http_status is None
    assert url.last_error_kind is None
    assert url.consecutive_failures == 0


def test_run_next_trial_success_does_not_mark_public_url_as_successful() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    previous_attempt = datetime.now(UTC) - timedelta(minutes=20)
    url = _url(
        url_id=1,
        original_url="https://example.com/trial-success",
        path="/trial-success",
        consecutive_failures=2,
        last_attempted_at=previous_attempt,
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py",
        capture_id=150,
        capture_kind="get",
        script_id=1,
        is_trial=True,
        trial_run_id=9,
    )

    result = runner.run_next(db)

    assert result == {
        "status": "trial_captured",
        "capture_id": 150,
        "capture_kind": "get",
        "script_id": 1,
        "script_path": "/scripts/test.py",
        "trial_run_id": 9,
    }
    assert url.last_attempted_at is not None
    assert url.last_attempted_at != previous_attempt
    assert url.last_success_at is None
    assert url.last_capture_id is None
    assert url.last_http_status == 503
    assert url.last_error_kind == "TimeoutError"
    assert url.consecutive_failures == 2
    assert apex.success_count == 0
    assert apex.failure_count == 0
    assert apex.cooldown_until is None


def test_run_next_hard_isolated_trial_success_omits_child_selected_fields() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/hard-trial", path="/hard-trial")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = TrialCapturedResult(package_id=5, trial_run_id=9)

    result = runner.run_next(db)

    assert result == {
        "status": "trial_captured",
        "package_id": 5,
        "trial_run_id": 9,
    }
    assert "capture_id" not in result
    assert "capture_kind" not in result
    assert "script_id" not in result
    assert "script_path" not in result
    assert "payload" not in result
    assert "error" not in result
    assert url.last_success_at is None
    assert url.last_capture_id is None
    assert apex.success_count == 0
    assert apex.failure_count == 0


def test_run_next_updates_url_latest_state_on_failure() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner.run_next(db)

    assert url.last_attempted_at is not None
    assert url.last_success_at is None
    assert url.consecutive_failures == 1
    assert url.last_error_kind == "RuntimeError"


def test_run_next_returns_blocked_trial_payload_without_incrementing_failure_count() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=1,
        original_url="https://example.com/test",
        path="/test",
        consecutive_failures=2,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    def blocked_result(_db, *, url: str, url_id: int | None = None):
        assert url == "https://example.com/test"
        assert url_id == 1
        return TrialBlockedResult(
            package_id=5,
            trial_run_id=9,
            blocked_url_id=11,
            url="https://example.com/test",
        )

    runner.script_execution.execute_url.side_effect = blocked_result

    result = runner.run_next(db)

    assert result == {
        "status": "blocked_trial_quota",
        "package_id": 5,
        "trial_run_id": 9,
        "blocked_url_id": 11,
        "reason": "trial_quota_exhausted",
    }
    assert url.last_attempted_at is not None
    assert url.last_success_at is None
    assert url.last_capture_id is None
    assert url.consecutive_failures == 2
    assert url.last_error_kind == "TimeoutError"
    assert apex.success_count == 0
    assert apex.failure_count == 0
    assert apex.cooldown_until is None


def test_run_next_trial_blocked_fresh_url_stays_out_of_frontier_after_cooldown() -> None:
    runner = FrontierRunner()
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=1,
        original_url="https://example.com/thread/fresh",
        path="/thread/fresh",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    def blocked_result(_db, *, url: str, url_id: int | None = None):
        assert url == "https://example.com/thread/fresh"
        assert url_id == 1
        url_row = db.query.return_value.all.return_value[0][0]
        url_row.last_error_kind = "blocked_trial_quota:11"
        return TrialBlockedResult(
            package_id=5,
            trial_run_id=9,
            blocked_url_id=11,
            url="https://example.com/thread/fresh",
        )

    runner.script_execution.execute_url.side_effect = blocked_result

    result = runner.run_next(db)

    assert result["status"] == "blocked_trial_quota"
    assert url.consecutive_failures == 0
    assert url.last_error_kind == "blocked_trial_quota:11"
    assert apex.failure_count == 0
    assert apex.success_count == 0

    apex.cooldown_until = datetime.now(UTC) - timedelta(seconds=1)
    projected = runner.project_frontier(db, include_suppressed=False)

    assert projected == []


def test_run_next_trial_failure_does_not_mark_public_url_or_domain_as_failed() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=1,
        original_url="https://example.com/trial-fail",
        path="/trial-fail",
        consecutive_failures=1,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = TrialExecutionError(
        package_id=5,
        trial_run_id=9,
        url="https://example.com/trial-fail",
        error_kind="RuntimeError",
    )

    result = runner.run_next(db)

    assert result == {
        "status": "trial_failed",
        "package_id": 5,
        "trial_run_id": 9,
        "error_kind": "RuntimeError",
        "reason": "trial_execution_failed",
    }
    assert url.last_attempted_at is not None
    assert url.last_success_at is None
    assert url.last_capture_id is None
    assert url.consecutive_failures == 1
    assert url.last_error_kind == "TimeoutError"
    assert apex.failure_count == 0
    assert apex.success_count == 0
    assert apex.cooldown_until is None


def test_run_next_updates_apex_domain_counters_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, cooldown_until=None, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )

    runner.run_next(db)

    assert apex.success_count == 1
    assert apex.cooldown_until is not None


def test_run_next_updates_apex_domain_counters_on_failure() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, cooldown_until=None, crawl_count=0)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner.run_next(db)

    assert apex.failure_count == 1
    assert apex.cooldown_until is not None


def test_run_next_skips_suppressed_urls() -> None:
    runner = _runner_with_hints(
        _hints(priority=-20, should_render=False, suppression="terminal-http", reason_tags=("terminal-http",))
    )
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/test", path="/test")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    result = runner.run_next(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()


def test_project_frontier_marks_banned_domain_as_suppressed() -> None:
    runner = FrontierRunner()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=30)
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        status="banned",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=future,
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = Url(
        id=1,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path="/topic",
        original_url="https://example.com/topic",
        consecutive_failures=0,
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])

    assert runner.project_frontier(db, include_suppressed=False) == []

    projected = runner.project_frontier(db, include_suppressed=True)

    assert projected[0].status == "suppressed"
    assert projected[0].eligible_by_domain is False
    assert projected[0].next_eligible_at is None
    assert projected[0].hints.suppression_hint == "domain-banned"
    assert "domain-banned" in projected[0].hints.reason_tags


def test_project_frontier_marks_paused_domain_with_cooldown_as_suppressed_without_next_eligible_at() -> None:
    runner = FrontierRunner()
    db = Mock()
    future = datetime.now(UTC) + timedelta(minutes=30)
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        status="paused",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=future,
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/topic", path="/topic")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    assert runner.project_frontier(db, include_suppressed=False) == []

    projected = runner.project_frontier(db, include_suppressed=True)

    assert projected[0].status == "suppressed"
    assert projected[0].hints.suppression_hint == "domain-paused"
    assert projected[0].eligible_by_domain is False
    assert projected[0].next_eligible_at is None


def test_next_decision_exposes_topic_scores_in_selected_payload() -> None:
    runner = FrontierRunner()
    db = Mock()
    selected = SimpleNamespace(
        frontier_id=3,
        url=SimpleNamespace(id=3, original_url="https://example.com/topic"),
        full_domain=SimpleNamespace(id=1, subdomain=None),
        apex_domain=SimpleNamespace(
            id=1,
            apex_hostname="example.com",
            status="active",
            success_count=0,
            failure_count=0,
            crawl_count=0,
            cooldown_until=None,
        ),
        hints=SimpleNamespace(
            priority_hint=80,
            should_render_hint=False,
            reason_tags=("content",),
            suppression_hint=None,
        ),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        topic_hit_score=88,
        topic_uncertainty_score=14,
        topic_breakdown={"anchor_match": 40},
    )
    runner.project_frontier = Mock(return_value=[selected])  # type: ignore[method-assign]

    decision = runner.next_decision(db)

    assert decision["selected"]["topic_hit_score"] == 88
    assert decision["selected"]["topic_uncertainty_score"] == 14
    assert decision["selected"]["topic_breakdown"] == {"anchor_match": 40}


def test_run_next_prefers_higher_priority_candidates() -> None:
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    low = _url(url_id=2, original_url="https://example.com/image.jpg", path="/image.jpg")
    high = _url(url_id=1, original_url="https://example.com/article/interesting-post", path="/article/interesting-post")
    db.query.return_value = _query_with_rows([(low, full, apex), (high, full, apex)])

    def hints_for(url: str, latest_state=None):
        if "article" in url:
            return _hints(priority=80, should_render=True)
        return _hints(priority=-40, should_render=False, suppression="non-html-asset", reason_tags=("asset",))

    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)
    runner.script_execution = Mock()
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=42, capture_kind="get", script_id=1
    )
    runner.run_next(db)

    assert "article" in runner.script_execution.execute_url.call_args.kwargs["url"]


def test_project_frontier_prefers_persisted_frontier_state_scores() -> None:
    runner = _runner_with_hints(_hints(priority=15, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/article", path="/article")
    state = TopicFrontierState(
        id=10,
        url_id=1,
        crawl_status="retry",
        priority_score=91,
        topic_score=88,
        uncertainty_score=17,
        retry_after=datetime.now(UTC) - timedelta(minutes=1),
        score_breakdown_json={"anchor_match": 44},
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)

    assert len(projected) == 1
    assert projected[0].status == "retry"
    assert projected[0].hints.priority_hint == 91
    assert projected[0].topic_hit_score == 88
    assert projected[0].topic_uncertainty_score == 17
    assert projected[0].topic_breakdown == {"anchor_match": 44}


def test_project_frontier_orders_by_topic_score_then_uncertainty_before_generic_priority() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    high_priority_low_topic = _url(
        url_id=1,
        original_url="https://example.com/high-priority-low-topic",
        path="/high-priority-low-topic",
    )
    high_topic_low_uncertainty = _url(
        url_id=2,
        original_url="https://example.com/high-topic-low-uncertainty",
        path="/high-topic-low-uncertainty",
    )
    high_topic_high_uncertainty = _url(
        url_id=3,
        original_url="https://example.com/high-topic-high-uncertainty",
        path="/high-topic-high-uncertainty",
    )
    db.query.return_value = _query_with_rows(
        [
            (
                high_priority_low_topic,
                full,
                apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=95,
                    topic_score=20,
                    uncertainty_score=80,
                ),
            ),
            (
                high_topic_low_uncertainty,
                full,
                apex,
                TopicFrontierState(
                    id=2,
                    url_id=2,
                    crawl_status="queued",
                    priority_score=10,
                    topic_score=80,
                    uncertainty_score=10,
                ),
            ),
            (
                high_topic_high_uncertainty,
                full,
                apex,
                TopicFrontierState(
                    id=3,
                    url_id=3,
                    crawl_status="queued",
                    priority_score=5,
                    topic_score=80,
                    uncertainty_score=60,
                ),
            ),
        ]
    )

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)

    assert [item.frontier_id for item in projected] == [3, 2, 1]


def test_project_frontier_applies_bounded_branch_yield_adjustment_to_ranking() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    high_apex = ApexDomain(id=1, apex_hostname="high.example.com", cooldown_until=None)
    low_apex = ApexDomain(id=2, apex_hostname="low.example.com", cooldown_until=None)
    high_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    low_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    high_url = _url(url_id=1, original_url="https://high.example.com/article", path="/article")
    low_url = _url(url_id=2, original_url="https://low.example.com/article", path="/article")
    candidate_query = _query_with_rows(
        [
            (
                high_url,
                high_full,
                high_apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=50,
                    topic_score=50,
                    uncertainty_score=20,
                ),
            ),
            (
                low_url,
                low_full,
                low_apex,
                TopicFrontierState(
                    id=2,
                    url_id=2,
                    crawl_status="queued",
                    priority_score=55,
                    topic_score=55,
                    uncertainty_score=20,
                ),
            ),
        ]
    )
    branch_yield_query = _branch_yield_query_with_rows(
        [
            BranchYieldMetric(
                scope_type="host",
                scope_key="high.example.com",
                yield_score=80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
            BranchYieldMetric(
                scope_type="host",
                scope_key="low.example.com",
                yield_score=-80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
        ]
    )

    def query_for(*args):
        if args == (BranchYieldMetric,):
            return branch_yield_query
        return candidate_query

    db.query.side_effect = query_for

    projected = runner.project_frontier(db, limit=2, include_suppressed=True)

    assert [item.url.original_url for item in projected] == [
        "https://high.example.com/article",
        "https://low.example.com/article",
    ]
    assert projected[0].topic_breakdown["branch_yield_adjustment"] == 10
    assert projected[0].branch_yield_adjustment == 10
    assert projected[1].topic_breakdown["branch_yield_adjustment"] == -10
    assert projected[1].branch_yield_adjustment == -10


def test_project_frontier_uses_branch_yield_for_current_topic_scorer_version() -> None:
    runner = _runner_with_hints(_hints(priority=10, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="versioned.example.com", cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://versioned.example.com/article", path="/article")
    candidate_query = _query_with_rows(
        [
            (
                url,
                full,
                apex,
                TopicFrontierState(
                    id=1,
                    url_id=1,
                    crawl_status="queued",
                    priority_score=50,
                    topic_score=50,
                    uncertainty_score=20,
                ),
            ),
        ]
    )
    branch_yield_query = _branch_yield_query_with_rows(
        [
            BranchYieldMetric(
                scope_type="host",
                scope_key="versioned.example.com",
                yield_score=80,
                scorer_version=TOPIC_LINK_SCORER_VERSION,
            ),
            BranchYieldMetric(
                scope_type="host",
                scope_key="versioned.example.com",
                yield_score=-80,
                scorer_version="other-scorer",
            ),
        ]
    )

    def query_for(*args):
        if args == (BranchYieldMetric,):
            return branch_yield_query
        return candidate_query

    db.query.side_effect = query_for

    projected = runner.project_frontier(db, limit=1, include_suppressed=True)

    assert projected[0].topic_breakdown["branch_yield_adjustment"] == 10
    assert projected[0].branch_yield_adjustment == 10


def test_project_frontier_queries_persisted_frontier_state() -> None:
    runner = _runner_with_hints(_hints(priority=15, should_render=False))
    db = Mock()
    db.query.return_value = _query_with_rows([])

    runner.project_frontier(db, limit=10, include_suppressed=True)

    db.query.assert_any_call(Url, FullDomain, ApexDomain, TopicFrontierState)
    db.query.assert_any_call(BranchYieldMetric)


def test_project_frontier_keeps_domain_policy_over_persisted_queued_state() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=True))
    db = Mock()
    apex = ApexDomain(
        id=1,
        apex_hostname="example.com",
        status="banned",
        success_count=0,
        failure_count=0,
        crawl_count=0,
        cooldown_until=None,
    )
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/article", path="/article")
    state = TopicFrontierState(
        id=12,
        url_id=1,
        crawl_status="queued",
        priority_score=80,
        topic_score=70,
        uncertainty_score=20,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    assert runner.project_frontier(db, limit=10, include_suppressed=False) == []

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)
    assert projected[0].status == "suppressed"
    assert projected[0].hints.suppression_hint == "domain-banned"


def test_project_frontier_uses_persisted_suppression_reason() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=True))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/search?q=test", path="/search?q=test")
    state = TopicFrontierState(
        id=11,
        url_id=1,
        crawl_status="suppressed",
        priority_score=1,
        topic_score=0,
        uncertainty_score=100,
        suppression_reason="calendar-trap",
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    projected = runner.project_frontier(db, limit=10, include_suppressed=True)

    assert len(projected) == 1
    assert projected[0].status == "suppressed"
    assert projected[0].hints.priority_hint == 1
    assert projected[0].hints.suppression_hint == "calendar-trap"
    assert "calendar-trap" in projected[0].hints.reason_tags


def test_run_next_updates_frontier_state_on_success() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/frontier-success", path="/frontier-success")
    state = TopicFrontierState(
        id=13,
        url_id=1,
        crawl_status="queued",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
        selected_count=0,
        success_count=0,
        failure_count=0,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=150, capture_kind="get", script_id=1
    )

    runner.run_next(db)

    assert state.last_selected_at is not None
    assert state.selected_count == 1
    assert state.success_count == 1
    assert state.failure_count == 0
    assert state.crawl_status == "revisit"
    assert state.retry_after is None
    assert state.revisit_after is not None


def test_run_next_updates_frontier_state_on_failure() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/frontier-failure", path="/frontier-failure")
    state = TopicFrontierState(
        id=14,
        url_id=1,
        crawl_status="queued",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
        selected_count=0,
        success_count=0,
        failure_count=0,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])
    runner.script_execution.execute_url.side_effect = RuntimeError("Network error")

    with pytest.raises(RuntimeError):
        runner.run_next(db)

    assert state.last_selected_at is not None
    assert state.selected_count == 1
    assert state.success_count == 0
    assert state.failure_count == 1
    assert state.crawl_status == "retry"
    assert state.retry_after is not None
    assert state.revisit_after is None


def test_run_next_does_not_execute_future_retry_state() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(hours=1)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/future-retry", path="/future-retry")
    state = TopicFrontierState(
        id=15,
        url_id=1,
        crawl_status="retry",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
        retry_after=future,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    result = runner.run_next(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()
    projected = runner.project_frontier(db, include_suppressed=True)
    assert projected[0].status == "blocked"
    assert projected[0].next_eligible_at == future


def test_run_next_does_not_execute_future_revisit_state() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    future = datetime.now(UTC) + timedelta(days=3)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/future-revisit", path="/future-revisit")
    state = TopicFrontierState(
        id=16,
        url_id=1,
        crawl_status="revisit",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
        revisit_after=future,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    result = runner.run_next(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()
    projected = runner.project_frontier(db, include_suppressed=True)
    assert projected[0].status == "blocked"
    assert projected[0].next_eligible_at == future


def test_run_next_does_not_execute_retired_frontier_state() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=1, original_url="https://example.com/retired", path="/retired")
    state = TopicFrontierState(
        id=17,
        url_id=1,
        crawl_status="retired",
        priority_score=80,
        topic_score=75,
        uncertainty_score=25,
    )
    db.query.return_value = _query_with_rows([(url, full, apex, state)])

    result = runner.run_next(db)

    assert result is None
    runner.script_execution.execute_url.assert_not_called()


def test_project_frontier_limit_applies_after_projection() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    urls = [_url(url_id=i, original_url=f"https://example.com/thread/{i}", path=f"/thread/{i}") for i in range(1, 6)]
    db.query.return_value = _query_with_rows([(url, full, apex) for url in reversed(urls)])

    projected = runner.project_frontier(db, limit=3, include_suppressed=False)

    assert len(projected) == 3
    assert [item.url.id for item in projected] == [1, 2, 3]


def test_project_frontier_suppresses_canonical_duplicate_urls_in_diagnostics() -> None:
    runner = _runner_with_hints(_hints(priority=60, should_render=True))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    canonical = _url(
        url_id=1,
        original_url="https://Example.com/thread/1?utm_source=newsletter#comments",
        path="/thread/1",
    )
    duplicate = _url(
        url_id=2,
        original_url="https://example.com/thread/1/",
        path="/thread/1/",
    )
    db.query.return_value = _query_with_rows([(canonical, full, apex), (duplicate, full, apex)])

    visible = runner.project_frontier(db, include_suppressed=False)
    diagnostic = runner.project_frontier(db, include_suppressed=True)

    assert [item.url.id for item in visible] == [1]
    assert [item.url.id for item in diagnostic] == [1, 2]
    assert diagnostic[0].status == "queued"
    assert diagnostic[1].status == "suppressed"
    assert diagnostic[1].hints.suppression_hint == "duplicate-canonical-url"
    assert "duplicate-canonical-url" in diagnostic[1].hints.reason_tags


def test_run_next_uses_current_failure_count_for_attempt_number() -> None:
    runner = _runner_with_hints(_hints(priority=70, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=80,
        original_url="https://example.com/retry-me",
        path="/retry-me",
        consecutive_failures=2,
        last_attempted_at=datetime.now(UTC),
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = RuntimeError("boom")

    with pytest.raises(RuntimeError):
        runner.run_next(db)

    assert url.consecutive_failures == 3
    assert apex.failure_count == 1
    assert apex.cooldown_until is not None


def test_frontier_runner_uses_stable_candidate_row_order() -> None:
    runner = FrontierRunner()
    db = Mock()
    query_mock = _query_with_rows([])
    db.query.return_value = query_mock

    runner._candidate_rows(db)

    query_mock.order_by.assert_called_once()



def test_run_next_success_resets_error_fields() -> None:
    runner = _runner_with_hints(_hints(priority=80, should_render=True))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(
        url_id=130,
        original_url="https://example.com/retry-success",
        path="/retry-success",
        consecutive_failures=2,
        last_attempted_at=datetime.now(UTC),
        last_http_status=503,
        last_error_kind="TimeoutError",
    )
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=150, capture_kind="get", script_id=1
    )

    runner.run_next(db)

    assert url.last_success_at is not None
    assert url.last_capture_id == 150
    assert url.last_http_status is None
    assert url.last_error_kind is None
    assert url.consecutive_failures == 0


def test_project_frontier_marks_blocked_items_after_projection() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    blocked_until = datetime.now(UTC) + timedelta(minutes=5)
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=blocked_until)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=90, original_url="https://example.com/thread/block-me", path="/thread/block-me")
    db.query.return_value = _query_with_rows([(url, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 1
    assert projected[0].status == "blocked"
    assert projected[0].next_eligible_at == blocked_until


def test_run_next_uses_first_eligible_projected_item() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    blocked_until = datetime.now(UTC) + timedelta(minutes=3)
    blocked_apex = ApexDomain(id=1, apex_hostname="blocked.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=blocked_until)
    allowed_apex = ApexDomain(id=2, apex_hostname="allowed.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    blocked_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    allowed_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    blocked_url = _url(url_id=70, original_url="https://blocked.example/thread/blocked", path="/thread/blocked")
    allowed_url = _url(url_id=71, original_url="https://allowed.example/thread/ok", path="/thread/ok")
    db.query.return_value = _query_with_rows([(blocked_url, blocked_full, blocked_apex), (allowed_url, allowed_full, allowed_apex)])
    runner.script_execution.execute_url.return_value = ScriptExecutionResult(
        script_path="/scripts/test.py", capture_id=77, capture_kind="get", script_id=1
    )

    result = runner.run_next(db)

    assert result["capture_id"] == 77
    assert runner.script_execution.execute_url.call_args.kwargs["url"] == "https://allowed.example/thread/ok"


def test_next_decision_summarizes_selected_candidate_and_blockers() -> None:
    db = Mock()
    blocked_until = datetime.now(UTC) + timedelta(minutes=3)
    blocked_apex = ApexDomain(id=1, apex_hostname="blocked.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=blocked_until)
    allowed_apex = ApexDomain(id=2, apex_hostname="allowed.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    suppressed_apex = ApexDomain(id=3, apex_hostname="assets.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    blocked_full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    allowed_full = FullDomain(id=2, apex_domain_id=2, subdomain=None)
    suppressed_full = FullDomain(id=3, apex_domain_id=3, subdomain=None)
    blocked_url = _url(url_id=70, original_url="https://blocked.example/thread/blocked", path="/thread/blocked")
    allowed_url = _url(url_id=71, original_url="https://allowed.example/thread/ok", path="/thread/ok")
    suppressed_url = _url(url_id=72, original_url="https://assets.example/static/logo.png", path="/static/logo.png")
    db.query.return_value = _query_with_rows(
        [
            (blocked_url, blocked_full, blocked_apex),
            (allowed_url, allowed_full, allowed_apex),
            (suppressed_url, suppressed_full, suppressed_apex),
        ]
    )

    def hints_for(url: str, latest_state=None):
        if url.endswith(".png"):
            return _hints(priority=-40, should_render=False, suppression="non-html-asset", reason_tags=("asset",))
        return _hints(priority=50, should_render=False)

    runner = FrontierRunner(evaluate_path_heuristics_fn=hints_for)

    decision = runner.next_decision(db)

    assert decision == {
        "status": "selected",
        "reason": "selected",
        "selected": {
            "frontier_id": 71,
            "url_id": 71,
            "url": "https://allowed.example/thread/ok",
            "status": "queued",
            "suggested_priority": 50,
            "reason": "content",
            "should_render": False,
            "suppression_hint": None,
            "next_eligible_at": None,
            "attempt_count": 0,
            "topic_hit_score": 0,
            "topic_uncertainty_score": 100,
            "topic_breakdown": {},
        },
        "counts": {
            "total": 3,
            "eligible": 1,
            "blocked": 1,
            "suppressed": 1,
        },
        "next_eligible_at": blocked_until.isoformat(),
    }


def test_run_next_failure_records_current_exception_kind() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    runner.script_execution = Mock()
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    url = _url(url_id=150, original_url="https://example.com/explode", path="/explode", consecutive_failures=1)
    db.query.return_value = _query_with_rows([(url, full, apex)])
    runner.script_execution.execute_url.side_effect = ValueError("boom")

    with pytest.raises(ValueError):
        runner.run_next(db)

    assert url.last_error_kind == "ValueError"
    assert url.consecutive_failures == 2



def test_project_frontier_limit_none_returns_all_projected_items() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    apex = ApexDomain(id=1, apex_hostname="example.com", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    urls = [_url(url_id=i, original_url=f"https://example.com/thread/{i}", path=f"/thread/{i}") for i in range(1, 4)]
    db.query.return_value = _query_with_rows([(url, full, apex) for url in urls])

    projected = runner.project_frontier(db, limit=None, include_suppressed=False)

    assert len(projected) == 3
    assert [item.url.id for item in projected] == [1, 2, 3]



def test_project_frontier_keeps_domain_below_quota_eligible() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    apex = ApexDomain(id=3, apex_hostname="below-quota.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=3, apex_domain_id=3, subdomain=None)
    recent_url = _url(
        url_id=210,
        original_url="https://below-quota.example/thread/recent",
        path="/thread/recent",
        last_attempted_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    db.query.return_value = _query_with_rows([(recent_url, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 1
    assert projected[0].status == "queued"
    assert projected[0].eligible_by_domain is True
    assert "domain-quota-window" not in projected[0].hints.reason_tags


def test_project_frontier_blocks_domain_at_quota_with_recent_attempts() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    apex = ApexDomain(id=4, apex_hostname="at-quota.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=4, apex_domain_id=4, subdomain=None)
    recent_one = _url(
        url_id=220,
        original_url="https://at-quota.example/thread/one",
        path="/thread/one",
        last_attempted_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    recent_two = _url(
        url_id=221,
        original_url="https://at-quota.example/thread/two",
        path="/thread/two",
        last_attempted_at=datetime.now(UTC) - timedelta(minutes=2),
    )
    db.query.return_value = _query_with_rows([(recent_one, full, apex), (recent_two, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 2
    assert all(item.status == "blocked" for item in projected)
    assert all(item.eligible_by_domain is False for item in projected)
    assert all(item.hints.suppression_hint == "domain-quota-window" for item in projected)
    assert all("domain-quota-window" in item.hints.reason_tags for item in projected)


def test_project_frontier_quota_blocked_item_has_next_eligible_at_set_to_earliest_window_release() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    now = datetime.now(UTC)
    apex = ApexDomain(id=10, apex_hostname="quota.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=None)
    full = FullDomain(id=10, apex_domain_id=10, subdomain=None)
    recent_one = _url(
        url_id=300,
        original_url="https://quota.example/page/one",
        path="/page/one",
        last_attempted_at=now - timedelta(minutes=1),
    )
    recent_two = _url(
        url_id=301,
        original_url="https://quota.example/page/two",
        path="/page/two",
        last_attempted_at=now - timedelta(minutes=2),
    )
    db.query.return_value = _query_with_rows([(recent_one, full, apex), (recent_two, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 2
    for item in projected:
        assert item.status == "blocked"
        assert item.next_eligible_at is not None
        assert item.next_eligible_at > now - timedelta(minutes=3)
        assert item.next_eligible_at == recent_two.last_attempted_at + _DOMAIN_QUOTA_WINDOW


def test_domain_next_eligible_at_returns_none_when_eligible() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    result = runner._domain_next_eligible_at(
        cooldown_until=None,
        over_quota=False,
        oldest_attempt_in_window=None,
        now=now,
    )
    assert result is None


def test_domain_next_eligible_at_returns_cooldown_when_only_cooldown_applies() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    result = runner._domain_next_eligible_at(
        cooldown_until=cooldown,
        over_quota=False,
        oldest_attempt_in_window=None,
        now=now,
    )
    assert result == cooldown


def test_domain_next_eligible_at_returns_quota_release_when_only_quota_applies() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    oldest_attempt = now - timedelta(minutes=2)
    result = runner._domain_next_eligible_at(
        cooldown_until=None,
        over_quota=True,
        oldest_attempt_in_window=oldest_attempt,
        now=now,
    )
    assert result == oldest_attempt + _DOMAIN_QUOTA_WINDOW


def test_domain_next_eligible_at_returns_later_of_cooldown_and_quota_when_both_apply() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    oldest_attempt = now - timedelta(minutes=1)
    quota_release = oldest_attempt + _DOMAIN_QUOTA_WINDOW
    result = runner._domain_next_eligible_at(
        cooldown_until=cooldown,
        over_quota=True,
        oldest_attempt_in_window=oldest_attempt,
        now=now,
    )
    assert result == max(cooldown, quota_release)


def test_domain_next_eligible_at_picks_cooldown_when_cooldown_is_later() -> None:
    runner = FrontierRunner()
    now = datetime.now(UTC)
    cooldown = now + timedelta(minutes=10)
    oldest_attempt = now - timedelta(minutes=4)
    result = runner._domain_next_eligible_at(
        cooldown_until=cooldown,
        over_quota=True,
        oldest_attempt_in_window=oldest_attempt,
        now=now,
    )
    assert result == cooldown


def test_project_frontier_combined_cooldown_and_quota_picks_later_release_time() -> None:
    runner = _runner_with_hints(_hints(priority=50, should_render=False))
    db = Mock()
    now = datetime.now(UTC)
    cooldown_time = now + timedelta(minutes=10)
    apex = ApexDomain(id=20, apex_hostname="both.example", success_count=0, failure_count=0, crawl_count=0, cooldown_until=cooldown_time)
    full = FullDomain(id=20, apex_domain_id=20, subdomain=None)
    recent_one = _url(
        url_id=400,
        original_url="https://both.example/page/one",
        path="/page/one",
        last_attempted_at=now - timedelta(minutes=1),
    )
    recent_two = _url(
        url_id=401,
        original_url="https://both.example/page/two",
        path="/page/two",
        last_attempted_at=now - timedelta(minutes=2),
    )
    db.query.return_value = _query_with_rows([(recent_one, full, apex), (recent_two, full, apex)])

    projected = runner.project_frontier(db, include_suppressed=True)

    assert len(projected) == 2
    for item in projected:
        assert item.status == "blocked"
        assert item.next_eligible_at is not None
        quota_release = recent_two.last_attempted_at + _DOMAIN_QUOTA_WINDOW
        assert item.next_eligible_at == max(cooldown_time, quota_release)
