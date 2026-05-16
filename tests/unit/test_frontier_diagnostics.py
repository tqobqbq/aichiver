from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api import routes_frontier
from webarchiver.api.routes_frontier import (
    create_crawl_job,
    diagnose_frontier,
    finish_crawl_job,
    frontier_attempts,
    frontier_decision_audits,
    frontier_host_budgets,
    frontier_jobs,
    frontier_learning_events,
    frontier_leases,
    list_frontier,
    pause_crawl_job,
    retire_frontier,
    retry_frontier,
    revisit_frontier,
    resume_crawl_job,
    run_next_frontier,
    suppress_frontier,
    update_host_budget_policy,
)
from webarchiver.db.models import TopicFrontierState, Url


_EMPTY_FRONTIER_STATE_FIELDS = {
    "retry_after": None,
    "revisit_after": None,
    "last_selected_at": None,
    "selected_count": 0,
    "success_count": 0,
    "failure_count": 0,
}


def _projected_item(
    *,
    frontier_id: int,
    url: str,
    status: str,
    priority: int,
    reason_tags: tuple[str, ...],
    should_render: bool,
    attempt_count: int,
    next_eligible_at: datetime | None = None,
    eligible_by_domain: bool = True,
    suppression_hint: str | None = None,
    topic_hit_score: int = 0,
    topic_uncertainty_score: int = 100,
    topic_breakdown: dict[str, int] | None = None,
    frontier_state=None,
):
    return SimpleNamespace(
        frontier_id=frontier_id,
        url=SimpleNamespace(
            id=frontier_id,
            original_url=url,
            last_capture_id=None,
            last_http_status=None,
            last_error_kind=None,
            consecutive_failures=attempt_count,
            last_attempted_at=None,
            last_success_at=None,
        ),
        full_domain=SimpleNamespace(id=6, subdomain="www"),
        apex_domain=SimpleNamespace(
            apex_hostname="example.com",
            success_count=2,
            failure_count=1,
            crawl_count=3,
            cooldown_until=next_eligible_at,
        ),
        hints=SimpleNamespace(
            priority_hint=priority,
            should_render_hint=should_render,
            reason_tags=reason_tags,
            suppression_hint=suppression_hint,
        ),
        status=status,
        eligible_by_domain=eligible_by_domain,
        next_eligible_at=next_eligible_at,
        attempt_count=attempt_count,
        topic_hit_score=topic_hit_score,
        topic_uncertainty_score=topic_uncertainty_score,
        topic_breakdown=topic_breakdown,
        frontier_state=frontier_state,
    )


def test_frontier_routes_exist() -> None:
    assert callable(list_frontier)
    assert callable(getattr(routes_frontier, "frontier_summary", None))
    assert callable(frontier_jobs)
    assert callable(create_crawl_job)
    assert callable(pause_crawl_job)
    assert callable(resume_crawl_job)
    assert callable(finish_crawl_job)
    assert callable(frontier_attempts)
    assert callable(frontier_host_budgets)
    assert callable(frontier_learning_events)
    assert callable(getattr(routes_frontier, "next_frontier_decision", None))
    assert callable(frontier_decision_audits)
    assert callable(frontier_leases)
    assert callable(getattr(routes_frontier, "expire_stale_frontier_leases", None))
    assert callable(diagnose_frontier)
    assert callable(run_next_frontier)
    assert callable(retry_frontier)
    assert callable(revisit_frontier)
    assert callable(retire_frontier)
    assert callable(suppress_frontier)
    assert callable(update_host_budget_policy)


def test_list_frontier_returns_runtime_projection_items_without_durable_frontier() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=3,
        url="https://example.com/article",
        status="queued",
        priority=50,
        reason_tags=("content", "new-candidate"),
        should_render=False,
        attempt_count=0,
        topic_hit_score=71,
        topic_uncertainty_score=22,
        topic_breakdown={"anchor_match": 40},
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier",
        return_value=[projected],
    ) as mock_project:
        result = list_frontier(db=db)

    assert result == {
        "items": [
            {
                "id": 3,
                "url_id": 3,
                "status": "queued",
                "depth": 0,
                "suggested_priority": 50,
                "reason": "content,new-candidate",
                "should_render": False,
                "suppression_hint": None,
                "next_eligible_at": None,
                "attempt_count": 0,
                "topic_hit_score": 71,
                "topic_uncertainty_score": 22,
                "topic_breakdown": {"anchor_match": 40},
                **_EMPTY_FRONTIER_STATE_FIELDS,
            }
        ]
    }
    mock_project.assert_called_once_with(db, limit=500, include_suppressed=False)


def test_list_frontier_includes_suppression_hint_field() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=31,
        url="https://example.com/asset.js",
        status="suppressed",
        priority=5,
        reason_tags=("asset",),
        should_render=False,
        attempt_count=0,
        suppression_hint="non-html-asset",
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier",
        return_value=[projected],
    ):
        result = list_frontier(db=db)

    assert result["items"] == [
        {
            "id": 31,
            "url_id": 31,
            "status": "suppressed",
            "depth": 0,
            "suggested_priority": 5,
            "reason": "asset",
            "should_render": False,
            "suppression_hint": "non-html-asset",
            "next_eligible_at": None,
            "attempt_count": 0,
            "topic_hit_score": 0,
            "topic_uncertainty_score": 100,
            "topic_breakdown": {},
            **_EMPTY_FRONTIER_STATE_FIELDS,
        }
    ]


def test_frontier_summary_aggregates_runtime_projection_for_operator_control_plane() -> None:
    db = MagicMock()
    frontier_summary = getattr(routes_frontier, "frontier_summary", None)
    assert callable(frontier_summary)
    quota_release = datetime.now(UTC) + timedelta(minutes=2)
    cooldown_release = datetime.now(UTC) + timedelta(minutes=5)
    projected = [
        _projected_item(
            frontier_id=1,
            url="https://example.com/new",
            status="queued",
            priority=50,
            reason_tags=("content",),
            should_render=False,
            attempt_count=0,
        ),
        _projected_item(
            frontier_id=2,
            url="https://example.com/retry",
            status="retry",
            priority=80,
            reason_tags=("retry-candidate",),
            should_render=True,
            attempt_count=2,
        ),
        _projected_item(
            frontier_id=3,
            url="https://example.com/cooldown",
            status="blocked",
            priority=20,
            reason_tags=("content",),
            should_render=False,
            attempt_count=1,
            next_eligible_at=cooldown_release,
            eligible_by_domain=False,
        ),
        _projected_item(
            frontier_id=4,
            url="https://example.com/quota",
            status="blocked",
            priority=20,
            reason_tags=("content", "domain-quota-window"),
            should_render=False,
            attempt_count=1,
            next_eligible_at=quota_release,
            eligible_by_domain=False,
            suppression_hint="domain-quota-window",
        ),
        _projected_item(
            frontier_id=5,
            url="https://example.com/asset.png",
            status="suppressed",
            priority=1,
            reason_tags=("asset",),
            should_render=False,
            attempt_count=0,
            suppression_hint="non-html-asset",
        ),
    ]

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier",
        return_value=projected,
    ) as mock_project:
        result = frontier_summary(db=db)

    assert result == {
        "total_count": 5,
        "eligible_count": 2,
        "blocked_count": 2,
        "suppressed_count": 1,
        "quota_blocked_count": 1,
        "next_eligible_at": quota_release.isoformat(),
        "status_counts": {
            "queued": 1,
            "retry": 1,
            "revisit": 0,
            "blocked": 2,
            "suppressed": 1,
        },
    }
    mock_project.assert_called_once_with(db, limit=500, include_suppressed=True)


def test_next_frontier_decision_returns_runner_decision_payload() -> None:
    db = MagicMock()
    expected = {
        "status": "selected",
        "reason": "selected",
        "selected": {"frontier_id": 4, "url": "https://example.com/page"},
        "counts": {"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0},
        "next_eligible_at": None,
    }
    next_frontier_decision = getattr(routes_frontier, "next_frontier_decision", None)
    assert callable(next_frontier_decision)

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.next_decision",
        return_value=expected,
    ) as mock_decision:
        result = next_frontier_decision(db=db)

    assert result == expected
    mock_decision.assert_called_once_with(db)


def test_frontier_decision_audits_returns_recent_persisted_decisions() -> None:
    created_at = datetime(2026, 5, 12, 9, 30, tzinfo=UTC)
    row = SimpleNamespace(
        id=10,
        decision_kind="run_next",
        status="captured",
        reason="selected",
        selected_url_id=4,
        selected_url="https://example.com/page",
        selected_status="queued",
        decision_json={"selected": {"frontier_id": 4}},
        counts_json={"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0},
        result_json={"capture_id": 44, "capture_kind": "get"},
        created_at=created_at,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db = MagicMock()
    db.query.return_value = query

    result = frontier_decision_audits(db=db)

    assert result == {
        "items": [
            {
                "id": 10,
                "decision_kind": "run_next",
                "status": "captured",
                "reason": "selected",
                "selected_url_id": 4,
                "selected_url": "https://example.com/page",
                "selected_status": "queued",
                "decision": {"selected": {"frontier_id": 4}},
                "counts": {"total": 1, "eligible": 1, "blocked": 0, "suppressed": 0},
                "result": {"capture_id": 44, "capture_kind": "get"},
                "created_at": "2026-05-12T09:30:00+00:00",
            }
        ]
    }


def test_frontier_leases_returns_recent_persisted_leases() -> None:
    created_at = datetime(2026, 5, 12, 9, 30, tzinfo=UTC)
    finished_at = datetime(2026, 5, 12, 9, 31, tzinfo=UTC)
    expires_at = datetime(2026, 5, 12, 9, 40, tzinfo=UTC)
    row = SimpleNamespace(
        id=12,
        url_id=4,
        url="https://example.com/page",
        lease_token="abc123",
        status="completed",
        expires_at=expires_at,
        finished_at=finished_at,
        result_json={"capture_id": 44, "capture_kind": "get"},
        created_at=created_at,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db = MagicMock()
    db.query.return_value = query

    result = frontier_leases(db=db)

    assert result == {
        "items": [
            {
                "id": 12,
                "url_id": 4,
                "url": "https://example.com/page",
                "lease_token": "abc123",
                "status": "completed",
                "expires_at": "2026-05-12T09:40:00+00:00",
                "finished_at": "2026-05-12T09:31:00+00:00",
                "result": {"capture_id": 44, "capture_kind": "get"},
                "created_at": "2026-05-12T09:30:00+00:00",
            }
        ]
    }


def test_frontier_attempts_returns_recent_attempt_facts() -> None:
    db = MagicMock()
    started_at = datetime(2026, 5, 16, 10, 0, tzinfo=UTC)
    finished_at = datetime(2026, 5, 16, 10, 1, tzinfo=UTC)
    row = SimpleNamespace(
        id=3,
        crawl_job_id=7,
        url_id=11,
        topic_frontier_state_id=13,
        frontier_lease_id=17,
        status="captured",
        selected_priority=80,
        selected_topic_score=70,
        selected_uncertainty_score=20,
        selected_frontier_status="queued",
        decision_reason="content,topic-hit",
        host_budget_snapshot_json={"host_budget_state_id": 5},
        result_json={"capture_id": 42},
        error_kind=None,
        error_message=None,
        started_at=started_at,
        finished_at=finished_at,
        created_at=started_at,
        updated_at=finished_at,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db.query.return_value = query

    result = frontier_attempts(db=db)

    assert result["items"][0] == {
        "id": 3,
        "crawl_job_id": 7,
        "url_id": 11,
        "topic_frontier_state_id": 13,
        "frontier_lease_id": 17,
        "status": "captured",
        "selected_priority": 80,
        "selected_topic_score": 70,
        "selected_uncertainty_score": 20,
        "selected_frontier_status": "queued",
        "decision_reason": "content,topic-hit",
        "host_budget_snapshot": {"host_budget_state_id": 5},
        "result": {"capture_id": 42},
        "error_kind": None,
        "error_message": None,
        "started_at": "2026-05-16T10:00:00+00:00",
        "finished_at": "2026-05-16T10:01:00+00:00",
        "created_at": "2026-05-16T10:00:00+00:00",
        "updated_at": "2026-05-16T10:01:00+00:00",
    }


def test_frontier_host_budgets_returns_recent_budget_states() -> None:
    db = MagicMock()
    cooldown = datetime(2026, 5, 16, 10, 5, tzinfo=UTC)
    row = SimpleNamespace(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        cooldown_until=cooldown,
        recent_success_count=2,
        recent_failure_count=1,
        crawl_count=3,
        in_flight_count=0,
        allowed_concurrency=1,
        rolling_latency_ms=None,
        rolling_yield_score=None,
        last_success_at=None,
        last_failure_at=None,
        last_policy_update_source="frontier_success",
        metadata_json={"note": "ok"},
        created_at=cooldown,
        updated_at=cooldown,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db.query.return_value = query

    result = frontier_host_budgets(db=db)

    assert result["items"][0]["id"] == 5
    assert result["items"][0]["host_key"] == "example.com"
    assert result["items"][0]["cooldown_until"] == "2026-05-16T10:05:00+00:00"
    assert result["items"][0]["metadata"] == {"note": "ok"}


def test_update_host_budget_policy_changes_runtime_limits() -> None:
    db = MagicMock()
    row = SimpleNamespace(
        id=5,
        apex_domain_id=1,
        host_key="example.com",
        status="active",
        cooldown_until=None,
        recent_success_count=0,
        recent_failure_count=0,
        crawl_count=0,
        in_flight_count=0,
        allowed_concurrency=1,
        rolling_latency_ms=None,
        rolling_yield_score=None,
        last_success_at=None,
        last_failure_at=None,
        last_policy_update_source=None,
        metadata_json=None,
        created_at=None,
        updated_at=None,
    )
    db.query.return_value.filter.return_value.one_or_none.return_value = row

    result = update_host_budget_policy(
        5,
        {"allowed_concurrency": 3, "status": "paused", "cooldown_until": "2026-05-16T11:30:00+00:00"},
        db=db,
    )

    assert row.allowed_concurrency == 3
    assert row.status == "paused"
    assert row.cooldown_until == datetime(2026, 5, 16, 11, 30, tzinfo=UTC)
    assert row.last_policy_update_source == "operator"
    assert result["allowed_concurrency"] == 3
    assert result["status"] == "paused"
    assert result["cooldown_until"] == "2026-05-16T11:30:00+00:00"
    db.commit.assert_called_once()


def test_frontier_learning_events_returns_recent_learning_events() -> None:
    db = MagicMock()
    created_at = datetime(2026, 5, 16, 10, 0, tzinfo=UTC)
    row = SimpleNamespace(
        id=9,
        event_type="frontier_attempt_success",
        source="auto",
        reviewed=False,
        reviewed_at=None,
        reviewer=None,
        review_status=None,
        review_note=None,
        url_id=11,
        topic_frontier_state_id=13,
        frontier_attempt_id=3,
        crawl_job_id=7,
        host_budget_state_id=5,
        scorer_version=None,
        policy_version=None,
        effective_at=created_at,
        supersedes_event_id=None,
        relates_to_event_id=None,
        before_json={"host_budget": {"crawl_count": 0}},
        after_json={"host_budget": {"crawl_count": 1}},
        evidence_json={"result": {"capture_id": 42}},
        created_at=created_at,
    )
    query = MagicMock()
    query.order_by.return_value.limit.return_value.all.return_value = [row]
    db.query.return_value = query

    result = frontier_learning_events(db=db)

    assert result["items"][0]["id"] == 9
    assert result["items"][0]["source"] == "auto"
    assert result["items"][0]["reviewed"] is False
    assert result["items"][0]["after"] == {"host_budget": {"crawl_count": 1}}


def test_frontier_jobs_returns_recent_crawl_jobs() -> None:
    db = MagicMock()
    created_at = datetime(2026, 5, 16, 10, 0, tzinfo=UTC)
    started_at = datetime(2026, 5, 16, 10, 1, tzinfo=UTC)
    row = SimpleNamespace(
        id=7,
        name="topic-run",
        status="active",
        topic="maria-sama",
        objective="find relevant pages",
        frontier_strategy="single-topic-best-first",
        scorer_version="scorer-v1",
        seed_urls_json=["https://example.com/start"],
        policy_snapshot_json={"max_depth": 2},
        started_at=started_at,
        paused_at=None,
        finished_at=None,
        stop_reason=None,
        created_at=created_at,
        updated_at=created_at,
    )
    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.list_crawl_jobs",
        return_value=[row],
    ) as mock_list:
        result = frontier_jobs(db=db)

    mock_list.assert_called_once_with(db, limit=50)
    assert result["items"] == [
        {
            "id": 7,
            "name": "topic-run",
            "status": "active",
            "topic": "maria-sama",
            "objective": "find relevant pages",
            "frontier_strategy": "single-topic-best-first",
            "scorer_version": "scorer-v1",
            "seed_urls": ["https://example.com/start"],
            "policy_snapshot": {"max_depth": 2},
            "started_at": "2026-05-16T10:01:00+00:00",
            "paused_at": None,
            "finished_at": None,
            "stop_reason": None,
            "created_at": "2026-05-16T10:00:00+00:00",
            "updated_at": "2026-05-16T10:00:00+00:00",
        }
    ]


def test_create_crawl_job_delegates_to_runner() -> None:
    db = MagicMock()
    row = SimpleNamespace(
        id=8,
        name="topic-run",
        status="active",
        topic=None,
        objective=None,
        frontier_strategy="single-topic-best-first",
        scorer_version=None,
        seed_urls_json=[],
        policy_snapshot_json=None,
        started_at=None,
        paused_at=None,
        finished_at=None,
        stop_reason=None,
        created_at=None,
        updated_at=None,
    )
    payload = {
        "name": "topic-run",
        "topic": "maria-sama",
        "objective": "find relevant pages",
        "seed_urls": ["https://example.com/start"],
    }
    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.create_crawl_job",
        return_value=row,
    ) as mock_create:
        result = create_crawl_job(payload, db=db)

    mock_create.assert_called_once_with(
        db,
        name="topic-run",
        topic="maria-sama",
        objective="find relevant pages",
        seed_urls=["https://example.com/start"],
    )
    assert result["id"] == 8
    assert result["name"] == "topic-run"


def test_pause_resume_and_finish_crawl_job_routes_delegate_to_runner() -> None:
    db = MagicMock()
    row = SimpleNamespace(
        id=9,
        name="topic-run",
        status="paused",
        topic=None,
        objective=None,
        frontier_strategy="single-topic-best-first",
        scorer_version=None,
        seed_urls_json=[],
        policy_snapshot_json=None,
        started_at=None,
        paused_at=None,
        finished_at=None,
        stop_reason=None,
        created_at=None,
        updated_at=None,
    )
    with patch("webarchiver.api.routes_frontier.service.frontier_runner.pause_crawl_job", return_value=row) as mock_pause:
        assert pause_crawl_job(9, db=db)["status"] == "paused"
    with patch("webarchiver.api.routes_frontier.service.frontier_runner.resume_crawl_job", return_value=row) as mock_resume:
        resume_crawl_job(9, db=db)
    with patch("webarchiver.api.routes_frontier.service.frontier_runner.finish_crawl_job", return_value=row) as mock_finish:
        finish_crawl_job(9, {"stop_reason": "operator"}, db=db)

    mock_pause.assert_called_once_with(db, 9)
    mock_resume.assert_called_once_with(db, 9)
    mock_finish.assert_called_once_with(db, 9, stop_reason="operator")


def test_expire_stale_frontier_leases_returns_marked_expired_leases() -> None:
    db = MagicMock()
    expire_stale_frontier_leases = getattr(routes_frontier, "expire_stale_frontier_leases", None)
    assert callable(expire_stale_frontier_leases)
    finished_at = datetime(2026, 5, 12, 10, 0, tzinfo=UTC)
    expires_at = datetime(2026, 5, 12, 9, 50, tzinfo=UTC)
    created_at = datetime(2026, 5, 12, 9, 40, tzinfo=UTC)
    row = SimpleNamespace(
        id=12,
        url_id=4,
        url="https://example.com/page",
        lease_token="expired-token",
        status="expired",
        expires_at=expires_at,
        finished_at=finished_at,
        result_json={"status": "expired", "reason": "lease_expired"},
        created_at=created_at,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.expire_stale_leases",
        return_value=[row],
    ) as mock_expire:
        result = expire_stale_frontier_leases(db=db)

    mock_expire.assert_called_once_with(db)
    assert result == {
        "expired_count": 1,
        "items": [
            {
                "id": 12,
                "url_id": 4,
                "url": "https://example.com/page",
                "lease_token": "expired-token",
                "status": "expired",
                "expires_at": "2026-05-12T09:50:00+00:00",
                "finished_at": "2026-05-12T10:00:00+00:00",
                "result": {"status": "expired", "reason": "lease_expired"},
                "created_at": "2026-05-12T09:40:00+00:00",
            }
        ],
    }


def test_diagnose_frontier_returns_runtime_projection_payload_without_durable_frontier() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=4,
        url="https://example.com/page",
        status="queued",
        priority=90,
        reason_tags=("content", "new-candidate"),
        should_render=True,
        attempt_count=1,
        topic_hit_score=63,
        topic_uncertainty_score=30,
        topic_breakdown={"path_match": 25},
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ) as mock_get_item, patch("webarchiver.api.routes_frontier.current_budget_score", return_value=77):
        result = diagnose_frontier(4, db=db)

    assert result == {
        "frontier_id": 4,
        "url": "https://example.com/page",
        "status": "queued",
        "eligible_by_time": True,
        "eligible_by_domain": True,
        "budget_score": 77,
        "domain": {
            "apex_hostname": "example.com",
            "success_count": 2,
            "failure_count": 1,
            "crawl_count": 3,
            "cooldown_until": None,
        },
        "full_domain": {
            "id": 6,
            "subdomain": "www",
        },
        "item": {
            "suggested_priority": 90,
            "reason": "content,new-candidate",
            "should_render": True,
            "suppression_hint": None,
            "attempt_count": 1,
            "next_eligible_at": None,
            "source_capture_kind": None,
            "source_capture_id": None,
            "topic_hit_score": 63,
            "topic_uncertainty_score": 30,
            "topic_breakdown": {"path_match": 25},
            **_EMPTY_FRONTIER_STATE_FIELDS,
        },
        "source_capture": {
            "script_id": None,
            "script_path": None,
            "final_url": None,
        },
    }
    mock_get_item.assert_called_once_with(db, 4)


def test_diagnose_frontier_includes_suppression_hint_field() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=41,
        url="https://example.com/image.png",
        status="suppressed",
        priority=2,
        reason_tags=("asset",),
        should_render=False,
        attempt_count=0,
        suppression_hint="non-html-asset",
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=11):
        result = diagnose_frontier(41, db=db)

    assert result["item"] == {
        "suggested_priority": 2,
        "reason": "asset",
        "should_render": False,
        "suppression_hint": "non-html-asset",
        "attempt_count": 0,
        "next_eligible_at": None,
        "source_capture_kind": None,
        "source_capture_id": None,
        "topic_hit_score": 0,
        "topic_uncertainty_score": 100,
        "topic_breakdown": {},
        **_EMPTY_FRONTIER_STATE_FIELDS,
    }


def test_diagnose_frontier_returns_persisted_frontier_state_fields() -> None:
    db = MagicMock()
    retry_after = datetime(2026, 5, 14, 12, 0, tzinfo=UTC)
    last_selected_at = datetime(2026, 5, 14, 11, 30, tzinfo=UTC)
    projected = _projected_item(
        frontier_id=44,
        url="https://example.com/retry",
        status="retry",
        priority=88,
        reason_tags=("content",),
        should_render=True,
        attempt_count=2,
        topic_hit_score=91,
        topic_uncertainty_score=12,
        topic_breakdown={"anchor_match": 44},
        frontier_state=SimpleNamespace(
            retry_after=retry_after,
            revisit_after=None,
            last_selected_at=last_selected_at,
            selected_count=3,
            success_count=1,
            failure_count=2,
        ),
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=19):
        result = diagnose_frontier(44, db=db)

    assert result["status"] == "retry"
    assert result["item"]["topic_hit_score"] == 91
    assert result["item"]["topic_uncertainty_score"] == 12
    assert result["item"]["topic_breakdown"] == {"anchor_match": 44}
    assert result["item"]["retry_after"] == "2026-05-14T12:00:00+00:00"
    assert result["item"]["revisit_after"] is None
    assert result["item"]["last_selected_at"] == "2026-05-14T11:30:00+00:00"
    assert result["item"]["selected_count"] == 3
    assert result["item"]["success_count"] == 1
    assert result["item"]["failure_count"] == 2


def test_frontier_serializers_default_missing_topic_breakdown_to_empty_dict() -> None:
    db = MagicMock()
    projected = _projected_item(
        frontier_id=42,
        url="https://example.com/no-breakdown",
        status="queued",
        priority=15,
        reason_tags=("content",),
        should_render=False,
        attempt_count=0,
    )
    delattr(projected, "topic_breakdown")

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.project_frontier",
        return_value=[projected],
    ):
        list_result = list_frontier(db=db)
    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=11):
        diagnose_result = diagnose_frontier(42, db=db)

    assert list_result["items"][0]["topic_breakdown"] == {}
    assert diagnose_result["item"]["topic_breakdown"] == {}


def test_retry_frontier_returns_recomputed_runtime_status() -> None:
    url_row = Url(
        id=9,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path="/retry-me",
        original_url="https://example.com/retry-me",
        last_attempted_at=datetime.now(UTC),
        last_success_at=None,
        last_capture_id=None,
        last_http_status=500,
        last_error_kind="RuntimeError",
        consecutive_failures=2,
    )
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = url_row
    projected = _projected_item(
        frontier_id=9,
        url=url_row.original_url,
        status="revisit",
        priority=25,
        reason_tags=("content", "revisit-candidate"),
        should_render=True,
        attempt_count=0,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ) as mock_get_item:
        result = retry_frontier(9, db=db)

    assert result == {"frontier_id": 9, "status": "revisit"}
    assert url_row.last_attempted_at is None
    assert url_row.last_http_status is None
    assert url_row.last_error_kind is None
    assert url_row.consecutive_failures == 0
    db.commit.assert_called_once()
    mock_get_item.assert_called_once_with(db, 9)


def test_retry_frontier_resets_persisted_frontier_state() -> None:
    url_row = Url(
        id=10,
        full_domain_id=1,
        scheme_code=1,
        method_code=1,
        path="/retry-state",
        original_url="https://example.com/retry-state",
        last_attempted_at=datetime.now(UTC),
        last_success_at=None,
        last_capture_id=None,
        last_http_status=500,
        last_error_kind="RuntimeError",
        consecutive_failures=2,
    )
    state = TopicFrontierState(
        id=20,
        url_id=10,
        crawl_status="retry",
        priority_score=50,
        topic_score=10,
        uncertainty_score=40,
        suppression_reason="temporary-error",
        retry_after=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
        revisit_after=datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
    )
    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = url_row
    state_query = MagicMock()
    state_query.filter.return_value.one_or_none.return_value = state
    db = MagicMock()
    db.query.side_effect = [url_query, state_query]
    projected = _projected_item(
        frontier_id=10,
        url=url_row.original_url,
        status="queued",
        priority=50,
        reason_tags=("manual-retry",),
        should_render=True,
        attempt_count=0,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ):
        result = retry_frontier(10, db=db)

    assert result == {"frontier_id": 10, "status": "queued"}
    assert state.crawl_status == "queued"
    assert state.suppression_reason is None
    assert state.retry_after is None
    assert state.revisit_after is None
    db.commit.assert_called_once()


def test_revisit_frontier_marks_state_for_immediate_revisit() -> None:
    url_row = Url(id=11, full_domain_id=1, scheme_code=1, method_code=1, path="/page", original_url="https://example.com/page")
    state = TopicFrontierState(
        id=21,
        url_id=11,
        crawl_status="queued",
        priority_score=50,
        topic_score=10,
        uncertainty_score=40,
        retry_after=datetime(2026, 5, 14, 12, 0, tzinfo=UTC),
    )
    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = url_row
    state_query = MagicMock()
    state_query.filter.return_value.one_or_none.return_value = state
    db = MagicMock()
    db.query.side_effect = [url_query, state_query]

    result = revisit_frontier(11, db=db)

    assert result == {"frontier_id": 11, "status": "revisit", "suppression_reason": None}
    assert state.crawl_status == "revisit"
    assert state.retry_after is None
    assert state.revisit_after is None
    assert state.suppression_reason is None
    db.commit.assert_called_once()


def test_retire_frontier_marks_state_retired() -> None:
    url_row = Url(id=12, full_domain_id=1, scheme_code=1, method_code=1, path="/old", original_url="https://example.com/old")
    state = TopicFrontierState(
        id=22,
        url_id=12,
        crawl_status="queued",
        priority_score=50,
        topic_score=10,
        uncertainty_score=40,
    )
    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = url_row
    state_query = MagicMock()
    state_query.filter.return_value.one_or_none.return_value = state
    db = MagicMock()
    db.query.side_effect = [url_query, state_query]

    result = retire_frontier(12, {"reason": "operator-retired"}, db=db)

    assert result == {"frontier_id": 12, "status": "retired", "suppression_reason": "operator-retired"}
    assert state.crawl_status == "retired"
    assert state.suppression_reason == "operator-retired"
    db.commit.assert_called_once()


def test_suppress_frontier_marks_state_suppressed_with_reason() -> None:
    url_row = Url(id=13, full_domain_id=1, scheme_code=1, method_code=1, path="/calendar", original_url="https://example.com/calendar")
    state = TopicFrontierState(
        id=23,
        url_id=13,
        crawl_status="queued",
        priority_score=50,
        topic_score=10,
        uncertainty_score=40,
    )
    url_query = MagicMock()
    url_query.filter.return_value.one_or_none.return_value = url_row
    state_query = MagicMock()
    state_query.filter.return_value.one_or_none.return_value = state
    db = MagicMock()
    db.query.side_effect = [url_query, state_query]

    result = suppress_frontier(13, {"reason": "calendar-trap"}, db=db)

    assert result == {"frontier_id": 13, "status": "suppressed", "suppression_reason": "calendar-trap"}
    assert state.crawl_status == "suppressed"
    assert state.suppression_reason == "calendar-trap"
    db.commit.assert_called_once()


def test_run_next_frontier_calls_service_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 5}

    with patch("webarchiver.api.routes_frontier.service.run_next_frontier", return_value=expected) as mock_run:
        result = run_next_frontier(db=db)

    assert result == expected
    mock_run.assert_called_once_with(db)


def test_run_next_frontier_passes_selected_proxy_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 5}

    with patch("webarchiver.api.routes_frontier.service.run_next_frontier", return_value=expected) as mock_run:
        result = run_next_frontier({"proxy_id": 8}, db=db)

    assert result == expected
    mock_run.assert_called_once_with(db, proxy_id=8)


def test_run_next_frontier_passes_selected_crawl_job_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 5}

    with patch("webarchiver.api.routes_frontier.service.run_next_frontier", return_value=expected) as mock_run:
        result = run_next_frontier({"crawl_job_id": 12}, db=db)

    assert result == expected
    mock_run.assert_called_once_with(db, crawl_job_id=12)


def test_diagnose_frontier_shows_domain_blocked_state() -> None:
    blocked_until = datetime.now(UTC) + timedelta(minutes=5)
    db = MagicMock()
    projected = _projected_item(
        frontier_id=5,
        url="https://example.com/blocked",
        status="blocked",
        priority=10,
        reason_tags=("other",),
        should_render=False,
        attempt_count=3,
        next_eligible_at=blocked_until,
        eligible_by_domain=False,
    )

    with patch(
        "webarchiver.api.routes_frontier.service.frontier_runner.get_frontier_item",
        return_value=projected,
    ), patch("webarchiver.api.routes_frontier.current_budget_score", return_value=33):
        result = diagnose_frontier(5, db=db)

    assert result["status"] == "blocked"
    assert result["eligible_by_domain"] is False
    assert result["item"]["next_eligible_at"] == blocked_until.isoformat()
    assert result["budget_score"] == 33
