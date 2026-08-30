from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import aichiver.application.execution.frontier.operator as frontier_operator
from aichiver.application.execution.frontier.operator import (
    _serialize_url,
    frontier_summary,
    retry_frontier,
)
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import GetUrlState


def test_get_url_error_kind_codec_round_trips_only_frozen_codes() -> None:
    for column_name in (
        "last_processing_error_kind",
        "last_fetch_error_kind",
    ):
        codec = GetUrlState.__table__.c[column_name].type

        assert codec.process_bind_param("timeout", None) == 16
        assert codec.process_result_value(16, None) is GetUrlErrorKind.TIMEOUT
        with pytest.raises(ValueError, match="invalid GetUrlErrorKind wire value"):
            codec.process_bind_param("new-unreviewed-kind", None)
        assert codec.process_result_value(21, None) is GetUrlErrorKind.UNKNOWN
        with pytest.raises(ValueError, match="invalid GetUrlErrorKind wire value"):
            codec.process_bind_param("unknown", None)


def test_frontier_api_projects_the_coded_kind_as_plain_wire_text() -> None:
    db = MagicMock()
    db.scalar.return_value = None
    payload = _serialize_url(
        db,
        SimpleNamespace(id=7, is_https=True, path="/failed"),
        SimpleNamespace(
            topic_score=10,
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
    )

    assert payload["last_processing_error_kind"] == "timeout"
    assert payload["last_fetch_error_kind"] == "network_error"
    assert payload["one_hop_score"] == 0
    assert payload["processing_completed_count"] == 7
    assert payload["last_complete_get_capture"] is None
    assert "last_error_kind" not in payload
    assert "last_capture_id" not in payload


def test_frontier_summary_projects_the_complete_durable_round() -> None:
    db = MagicMock()
    db.query.return_value.count.return_value = 10
    db.query.return_value.filter.return_value.count.side_effect = (2, 1)
    db.get.return_value = SimpleNamespace(
        cursor=4,
        sweep_started_at=datetime(2026, 8, 23, tzinfo=UTC),
        fixed_tail=9,
        threshold_round=750_000,
        urgency_policy_version="0123456789abcdef",
    )

    payload = frontier_summary(db)

    assert payload["sweep"] == {
        "persisted_cursor": 4,
        "sweep_started_at": 1_787_443_200,
        "fixed_tail": 9,
        "threshold_round": 750_000,
        "urgency_policy_version": "0123456789abcdef",
    }


def test_retry_resets_only_processing_eligibility(monkeypatch) -> None:
    observed_at = datetime(2026, 8, 17, tzinfo=UTC)
    state = SimpleNamespace(
        score=1,
        topic_score=2,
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

    retry_frontier(db, 7)

    assert state.last_processing_attempted_at is None
    assert state.last_processing_error_kind is None
    assert state.processing_consecutive_failures == 0
    assert state.suppression_reason is None
    assert state.last_processing_success_at is observed_at
    assert state.processing_completed_count == 8
    assert state.one_hop_score is None
    assert state.last_fetch_attempted_at is observed_at
    assert state.last_fetch_success_at is observed_at
    assert state.last_fetch_error_kind is GetUrlErrorKind.NETWORK_ERROR
    assert state.last_http_status == 503
    db.commit.assert_called_once_with()
