from datetime import UTC, datetime
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aichiver.api.routes.tables.serialization import (
    table_json_value as _table_json_value,
)
import aichiver.application.execution.frontier.operator as frontier_operator
from aichiver.application.execution.frontier.operator import (
    _serialize_url,
    retry_frontier,
)
from aichiver.db.enums import GetUrlErrorKind, HumanSubjectKind
from aichiver.db.models import FullDomain, GetUrl, GetUrlState
from aichiver.site_ai.authoring.tools.queries_apex import _query_apex_urls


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
        with pytest.raises(ValueError, match="unknown stored GetUrlErrorKind code"):
            codec.process_result_value(21, None)


def test_frontier_api_projects_the_coded_kind_as_plain_wire_text() -> None:
    payload = _serialize_url(
        SimpleNamespace(id=7, is_https=True, path="/failed"),
        SimpleNamespace(
            topic_score=10,
            uncertainty=20,
            score=30,
            score_version=4,
            suppression_reason=None,
            last_processing_attempted_at=None,
            last_processing_success_at=None,
            last_processing_error_kind=GetUrlErrorKind.TIMEOUT,
            processing_consecutive_failures=1,
            last_fetch_attempted_at=None,
            last_fetch_success_at=None,
            last_fetch_error_kind=GetUrlErrorKind.NETWORK_ERROR,
            last_http_status=503,
            last_complete_get_capture_id=9_007_199_254_740_993,
        ),
        SimpleNamespace(subdomain=None),
        SimpleNamespace(apex_hostname="example.com"),
    )

    assert payload["last_processing_error_kind"] == "timeout"
    assert payload["last_fetch_error_kind"] == "network_error"
    assert payload["last_complete_get_capture"] == {
        "kind": "get",
        "id": "9007199254740993",
    }
    assert "last_error_kind" not in payload
    assert "last_capture_id" not in payload


def test_retry_resets_only_processing_eligibility(monkeypatch) -> None:
    observed_at = datetime(2026, 8, 17, tzinfo=UTC)
    state = SimpleNamespace(
        score=1,
        topic_score=2,
        uncertainty=3,
        score_version=4,
        suppression_reason="operator",
        last_processing_attempted_at=observed_at,
        last_processing_success_at=observed_at,
        last_processing_error_kind=GetUrlErrorKind.TIMEOUT,
        processing_consecutive_failures=3,
        last_fetch_attempted_at=observed_at,
        last_fetch_success_at=observed_at,
        last_fetch_error_kind=GetUrlErrorKind.NETWORK_ERROR,
        last_http_status=503,
        last_complete_get_capture_id=9_007_199_254_740_993,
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
    assert state.last_fetch_attempted_at is observed_at
    assert state.last_fetch_success_at is observed_at
    assert state.last_fetch_error_kind is GetUrlErrorKind.NETWORK_ERROR
    assert state.last_http_status == 503
    assert state.last_complete_get_capture_id == 9_007_199_254_740_993
    db.commit.assert_called_once_with()


def test_state_table_materializes_the_complete_get_capture_as_a_typed_ref() -> None:
    value = _table_json_value(
        "get_url_states",
        "last_complete_get_capture_id",
        9_007_199_254_740_993,
        row=SimpleNamespace(),
    )

    assert value == {"kind": "get", "id": "9007199254740993"}
    assert _table_json_value(
        "post_captures",
        "id",
        9_007_199_254_740_993,
        row=SimpleNamespace(),
    ) == {"kind": "post", "id": "9007199254740993"}
    assert _table_json_value(
        "human_labels",
        "subject_id",
        9_007_199_254_740_993,
        row=SimpleNamespace(subject_kind=HumanSubjectKind.GET_CAPTURE),
    ) == {"kind": "get", "id": "9007199254740993"}


def test_apex_url_query_exposes_separate_processing_fetch_and_capture_facts() -> None:
    observed_at = datetime(2026, 8, 17, tzinfo=UTC)
    url = SimpleNamespace(id=7, is_https=True, path="/facts")
    state = SimpleNamespace(
        score=1,
        topic_score=2,
        uncertainty=3,
        score_version=4,
        last_processing_attempted_at=observed_at,
        last_processing_success_at=None,
        last_processing_error_kind=GetUrlErrorKind.TIMEOUT,
        processing_consecutive_failures=5,
        last_fetch_attempted_at=observed_at,
        last_fetch_success_at=None,
        last_fetch_error_kind=GetUrlErrorKind.NETWORK_ERROR,
        last_http_status=503,
        last_complete_get_capture_id=9_007_199_254_740_993,
        suppression_reason=None,
    )
    full_domain = SimpleNamespace(subdomain=None)

    class Query:
        def __init__(self, rows) -> None:
            self.rows = rows

        def join(self, *_args):
            return self

        def filter(self, *_args):
            return self

        def order_by(self, *_args):
            return self

        def offset(self, _value):
            return self

        def limit(self, _value):
            return self

        def all(self):
            return self.rows

        def count(self):
            return len(self.rows)

    class Database:
        def query(self, *models):
            if models == (GetUrl, GetUrlState, FullDomain):
                return Query([(url, state, full_domain)])
            if models == (GetUrl,):
                return Query([url])
            raise AssertionError(f"unexpected query models: {models!r}")

    context = SimpleNamespace(
        db=Database(),
        apex_domain_id=11,
        apex_hostname="example.com",
    )

    payload = _query_apex_urls(context, {})
    item = payload["items"][0]

    assert item["last_processing_error_kind"] == "timeout"
    assert item["last_fetch_error_kind"] == "network_error"
    assert item["last_complete_get_capture"] == {
        "kind": "get",
        "id": "9007199254740993",
    }
    assert "last_error_kind" not in item
    assert "has_success" not in item
    json.dumps(payload)
