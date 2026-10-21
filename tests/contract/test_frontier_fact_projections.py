from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import aichiver.crawl.frontier.operator as frontier_operator
from aichiver.crawl.frontier.operator import (
    _serialize_url,
    frontier_page,
    frontier_sweep,
    retry_frontier,
)
from aichiver.capture_identity import capture_id_wire
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import GetUrlState


def test_get_url_error_kind_codec_round_trips_only_frozen_codes() -> None:
    assert {kind.value: kind.code for kind in GetUrlErrorKind} == {
        "network_error": 0, "timeout": 1, "not_found": 2,
        "validation_error": 3, "permission_denied": 4, "runtime_error": 5,
        "content_decoding_error": 6,
    }
    for column_name in ("last_processing_error_kind", "last_fetch_error_kind"):
        codec = GetUrlState.__table__.c[column_name].type

        for kind in GetUrlErrorKind:
            assert codec.process_bind_param(kind.value, None) == kind.code
            assert codec.process_result_value(kind.code, None) is kind
        for invalid in ("new-unreviewed-kind", "unknown"):
            with pytest.raises(ValueError):
                codec.process_bind_param(invalid, None)


def test_frontier_api_projects_the_coded_kind_as_plain_wire_text() -> None:
    payload = _serialize_url(
        SimpleNamespace(id=7, is_https=True, path="/failed"),
        SimpleNamespace(
            topic_score=10,
            discovery_score=15,
            one_hop_score=0,
            uncertainty=20,
            score=30,
            score_version=4,
            suppression_reason=None,
            last_processing_attempted_at=None,
            last_processing_success_at=None,
            last_processing_error_kind=GetUrlErrorKind.TIMEOUT,
            processing_completed_count=7,
            processing_consecutive_failures=1,
            last_fetch_attempted_at=None,
            last_fetch_success_at=None,
            last_fetch_error_kind=GetUrlErrorKind.NETWORK_ERROR,
            last_http_status=503,
        ),
        SimpleNamespace(subdomain=None),
        SimpleNamespace(apex_hostname="example.com"),
        latest_capture_id=None,
    )

    assert payload["last_processing_error_kind"] == "timeout"
    assert payload["last_fetch_error_kind"] == "network_error"
    assert payload["one_hop_score"] == 0
    assert payload["discovery_score"] == 15
    assert payload["processing_completed_count"] == 7
    assert payload["last_complete_get_capture"] is None
    assert "last_error_kind" not in payload
    assert "last_capture_id" not in payload


def test_frontier_sweep_projects_the_complete_durable_round() -> None:
    db = MagicMock()
    db.get.return_value = SimpleNamespace(
        cursor=4,
        sweep_started_at=datetime(2026, 8, 23, tzinfo=UTC),
        fixed_tail=9,
        threshold_round=750_000,
        urgency_policy_state='{"profile":"0123456789abcdef"}',
    )

    assert frontier_sweep(db) == {
        "persisted_cursor": 4,
        "sweep_started_at": 1_787_443_200,
        "fixed_tail": 9,
        "threshold_round": 750_000,
        "urgency_policy_state": '{"profile":"0123456789abcdef"}',
    }
    db.query.assert_not_called()


def test_frontier_sweep_is_absent_before_the_first_round() -> None:
    db = MagicMock()
    db.get.return_value = None

    assert frontier_sweep(db) is None


def test_retry_resets_only_processing_eligibility(monkeypatch) -> None:
    observed_at = datetime(2026, 8, 17, tzinfo=UTC)
    state = SimpleNamespace(
        score=1,
        topic_score=2,
        discovery_score=5,
        one_hop_score=None,
        uncertainty=3,
        score_version=4,
        suppression_reason="operator",
        last_processing_attempted_at=observed_at,
        last_processing_success_at=observed_at,
        last_processing_error_kind=GetUrlErrorKind.TIMEOUT,
        processing_completed_count=8,
        processing_consecutive_failures=3,
        last_fetch_attempted_at=observed_at,
        last_fetch_success_at=observed_at,
        last_fetch_error_kind=GetUrlErrorKind.NETWORK_ERROR,
        last_http_status=503,
    )
    item = SimpleNamespace(id=7, is_https=True, path="/retry")
    full_domain = SimpleNamespace(subdomain=None)
    apex = SimpleNamespace(apex_hostname="example.com")
    monkeypatch.setattr(
        frontier_operator,
        "_frontier_url_or_404",
        lambda _db, _frontier_id: (item, state, full_domain, apex),
    )
    db = MagicMock()
    db.scalar.return_value = None

    retry_frontier(db, 7)

    assert state.last_processing_attempted_at is None
    assert state.last_processing_error_kind is None
    assert state.processing_consecutive_failures == 0
    assert state.suppression_reason is None
    assert state.last_processing_success_at is observed_at
    assert state.processing_completed_count == 8
    assert state.one_hop_score is None
    assert state.discovery_score == 5
    assert state.last_fetch_attempted_at is observed_at
    assert state.last_fetch_success_at is observed_at
    assert state.last_fetch_error_kind is GetUrlErrorKind.NETWORK_ERROR
    assert state.last_http_status == 503
    db.commit.assert_called_once_with()


class _PageQuery:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows

    def join(self, *_args: object) -> "_PageQuery":
        return self

    def filter(self, *_args: object) -> "_PageQuery":
        return self

    def order_by(self, *_args: object) -> "_PageQuery":
        return self

    def limit(self, value: int) -> "_PageQuery":
        return _PageQuery(self.rows[:value])

    def all(self) -> list[tuple[object, ...]]:
        return self.rows


class _PageDb:
    """Serve one frontier page and record every statement it costs."""

    def __init__(self, rows: list[tuple[object, ...]], captures: list[tuple[int, int]]):
        self.rows = rows
        self.captures = captures
        self.query_count = 0
        self.executed: list[str] = []

    def query(self, *_models: object) -> _PageQuery:
        self.query_count += 1
        return _PageQuery(self.rows)

    def execute(self, statement: object) -> MagicMock:
        self.executed.append(str(statement))
        result = MagicMock()
        result.all.return_value = self.captures
        return result


def _page_row(url_id: int) -> tuple[object, ...]:
    return (
        SimpleNamespace(id=url_id, is_https=True, path=f"/{url_id}"),
        SimpleNamespace(
            score=1,
            topic_score=2,
            discovery_score=5,
            one_hop_score=None,
            uncertainty=3,
            score_version=4,
            suppression_reason=None,
            last_processing_attempted_at=None,
            last_processing_success_at=None,
            last_processing_error_kind=None,
            processing_completed_count=0,
            processing_consecutive_failures=0,
            last_fetch_attempted_at=None,
            last_fetch_success_at=None,
            last_fetch_error_kind=None,
            last_http_status=None,
        ),
        SimpleNamespace(subdomain=None),
        SimpleNamespace(apex_hostname="example.com"),
    )


def test_frontier_page_costs_one_latest_capture_query_for_any_row_count() -> None:
    rows = [_page_row(url_id) for url_id in (10, 11, 12)]
    # URL 11 has no Capture at all; the greatest id wins for the others.
    db = _PageDb(rows, captures=[(10, 41), (12, 77)])

    payload = frontier_page(db, after_url_id=None, limit=50)

    assert db.query_count == 1
    assert len(db.executed) == 1
    assert [item["id"] for item in payload["items"]] == [10, 11, 12]
    assert [item["discovery_score"] for item in payload["items"]] == [5, 5, 5]
    assert [item["last_complete_get_capture"] for item in payload["items"]] == [
        {"kind": "get", "id": capture_id_wire(41)},
        None,
        {"kind": "get", "id": capture_id_wire(77)},
    ]


def test_an_empty_frontier_page_asks_for_no_capture_evidence() -> None:
    db = _PageDb([], captures=[])

    payload = frontier_page(db, after_url_id=None, limit=50)

    assert payload["items"] == []
    assert db.executed == []
