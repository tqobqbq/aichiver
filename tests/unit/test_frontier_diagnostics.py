from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api import routes_frontier
from webarchiver.api.routes_frontier import (
    diagnose_frontier,
    frontier_decision_audits,
    frontier_leases,
    list_frontier,
    retry_frontier,
    run_next_frontier,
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
    assert callable(getattr(routes_frontier, "next_frontier_decision", None))
    assert callable(frontier_decision_audits)
    assert callable(frontier_leases)
    assert callable(getattr(routes_frontier, "expire_stale_frontier_leases", None))
    assert callable(diagnose_frontier)
    assert callable(run_next_frontier)
    assert callable(retry_frontier)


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
