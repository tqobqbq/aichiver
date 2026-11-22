from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aichiver.crawl.frontier.operator import (
    _serialize_url,
    frontier_page,
    frontier_sweep,
    retry_frontier,
)
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import GetUrlState


def test_get_url_error_kind_codec_round_trips_only_frozen_codes() -> None:
    assert {kind.value: kind.code for kind in GetUrlErrorKind} == {
        "network_error": 0, "timeout": 1, "not_found": 2,
        "validation_error": 3, "permission_denied": 4, "runtime_error": 5,
        "content_decoding_error": 6, "http_error": 7,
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
            epistemic=20,
            page_pct=None,
            best_parent_pct=850,
            frontier_rank=1001,
            admission_propensity=50,
            score=30,
            score_version=4,
            discovered_kind=SimpleNamespace(value="page"), response_kind=None,
            admitted=False,
            suppression_reason=None,
            last_processing_attempted_at=None,
            last_processing_error_kind=GetUrlErrorKind.TIMEOUT,
            processing_completed_count=7,
            processing_consecutive_failures=1,
            last_fetch_attempted_at=None,
            last_fetch_success_at=None,
            last_fetch_error_kind=GetUrlErrorKind.NETWORK_ERROR,
            last_http_status=503,
        ),
        SimpleNamespace(id=1, subdomain=None),
        SimpleNamespace(id=1, apex_hostname="example.com", site_ai_package_id=0),
    )

    assert payload == {
        "full_domain_id": 1, "apex_domain_id": 1, "apex_hostname": "example.com", "site_ai_package_id": 0,
        "discovered_kind": "page", "response_kind": None, "processing_completed_count": 7, "last_fetch_success_at": None,
        "id": 7, "url": "https://example.com/failed", "score": 30,
        "epistemic": 20, "page_percentile": None, "best_parent_percentile": 850, "frontier_rank": 1001,
        "admission_propensity": 50, "admitted": False,
        "suppression_reason": None, "last_processing_error_kind": "timeout",
        "processing_consecutive_failures": 1,
        "last_fetch_error_kind": "network_error", "last_http_status": 503,
    }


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


def test_retry_resets_only_processing_eligibility() -> None:
    observed_at = datetime(2026, 8, 17, tzinfo=UTC)
    state = SimpleNamespace(
        score=1,
        epistemic=3,
        score_version=4,
        suppression_reason="operator",
        last_processing_attempted_at=observed_at,
        last_processing_error_kind=GetUrlErrorKind.TIMEOUT,
        processing_completed_count=8,
        processing_consecutive_failures=3,
        last_fetch_attempted_at=observed_at,
        last_fetch_success_at=observed_at,
        last_fetch_error_kind=GetUrlErrorKind.NETWORK_ERROR,
        last_http_status=503,
    )
    db = MagicMock()
    db.get.return_value = state

    retry_frontier(db, 7)

    assert state.last_processing_attempted_at is None
    assert state.last_processing_error_kind is None
    assert state.processing_consecutive_failures == 0
    assert state.suppression_reason is None
    assert state.processing_completed_count == 8
    assert state.epistemic == 3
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

    def offset(self, value: int) -> "_PageQuery":
        return _PageQuery(self.rows[value:])

    def limit(self, value: int) -> "_PageQuery":
        return _PageQuery(self.rows[:value])

    def all(self) -> list[tuple[object, ...]]:
        return self.rows


class _PageDb:
    """Serve one frontier page and record every statement it costs."""

    def __init__(self, rows: list[tuple[object, ...]]):
        self.rows = rows
        self.query_count = 0

    def query(self, *_models: object) -> _PageQuery:
        self.query_count += 1
        return _PageQuery(self.rows)

    def execute(self, _statement: object):
        raise AssertionError("frontier page must not query capture evidence")


def _page_row(url_id: int) -> tuple[object, ...]:
    return (
        SimpleNamespace(id=url_id, is_https=True, path=f"/{url_id}"),
        SimpleNamespace(
            score=1,
            epistemic=3,
            page_pct=None,
            best_parent_pct=None,
            frontier_rank=1001,
            admission_propensity=1000,
            score_version=4,
            discovered_kind=SimpleNamespace(value="page"), response_kind=None,
            admitted=False,
            suppression_reason=None,
            last_processing_attempted_at=None,
            last_processing_error_kind=None,
            processing_completed_count=0,
            processing_consecutive_failures=0,
            last_fetch_attempted_at=None,
            last_fetch_success_at=None,
            last_fetch_error_kind=None,
            last_http_status=None,
        ),
        SimpleNamespace(id=1, subdomain=None),
        SimpleNamespace(id=1, apex_hostname="example.com", site_ai_package_id=0),
    )


@pytest.mark.parametrize("limit, ids, has_more, cursor", [
    (50, [12, 11, 10], False, None),
    (2, [12, 11], True, 11),
])
def test_frontier_page_reads_only_the_listed_url_facts(limit, ids, has_more, cursor) -> None:
    db = _PageDb([_page_row(url_id) for url_id in (12, 11, 10)])

    payload = frontier_page(db, before_url_id=None, limit=limit)

    assert db.query_count == 1
    assert set(payload) == {"items", "has_more", "next_cursor"}
    assert [item["id"] for item in payload["items"]] == ids
    assert all(item["admitted"] is False for item in payload["items"])
    assert payload["has_more"] is has_more
    assert payload["next_cursor"] == cursor


def test_an_empty_frontier_page_asks_for_no_capture_evidence() -> None:
    db = _PageDb([])

    payload = frontier_page(db, before_url_id=42, limit=50)

    assert payload == {"items": [], "has_more": False, "next_cursor": None}
