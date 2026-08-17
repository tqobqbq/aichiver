from __future__ import annotations

from datetime import UTC, datetime

import pytest

from webarchiver.api.keyset import CursorError
from webarchiver.api.routes_topic_review import _history_cursor, _review_cursor
from webarchiver.application import topic_review
from webarchiver.application.topic_review_payloads import label_studio_url_id
from webarchiver.application.topic_review import TopicReviewService
from webarchiver.db.enums import TopicPageLabel, TopicTermStatus
from webarchiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
)
from webarchiver.url_identity import path_digest


@pytest.mark.parametrize("value", (-(1 << 31), -1, 0, 1, (1 << 31) - 1))
def test_label_studio_url_id_accepts_the_full_signed_int32_domain(value: int) -> None:
    assert label_studio_url_id({"data": {"url_id": value}}) == value
    assert label_studio_url_id({"id": f"topic-review-url-{value}"}) == value


@pytest.mark.parametrize(
    "task",
    (
        {"data": {"url_id": True}},
        {"data": {"url_id": 1 << 31}},
        {"id": "topic-review-url--0"},
        {"id": "topic-review-url-01"},
        {"id": f"topic-review-url-{1 << 31}"},
    ),
)
def test_label_studio_url_id_rejects_noncanonical_or_out_of_range_values(
    task: dict[str, object],
) -> None:
    with pytest.raises(ValueError):
        label_studio_url_id(task)


def test_topic_review_cursors_accept_full_signed_int32_identities() -> None:
    minimum = -(1 << 31)

    assert _review_cursor(
        {
            "topic_score": 1,
            "uncertainty": 2,
            "priority": 3,
            "url_id": minimum,
        }
    ) == (1, 2, 3, minimum)
    assert _history_cursor({"created_us": 0, "id": minimum}) == (
        datetime(1970, 1, 1, tzinfo=UTC),
        minimum,
    )


@pytest.mark.parametrize("field", ("url_id", "id"))
def test_topic_review_cursors_reject_ids_outside_signed_int32(field: str) -> None:
    key = {
        "topic_score": 1,
        "uncertainty": 2,
        "priority": 3,
        "url_id": 1,
        "created_us": 0,
        "id": 1,
        field: 1 << 31,
    }

    with pytest.raises(CursorError):
        (_review_cursor if field == "url_id" else _history_cursor)(key)


def test_mine_content_term_candidates_delegates_to_content_miner(monkeypatch) -> None:
    db = object()
    observed: dict[str, object] = {}

    def fake_mine(session, *, parameters):
        observed["session"] = session
        observed["top_k"] = parameters.top_k
        return {"profile": "content-term-mining-v3", "new_candidates": 1}

    service = TopicReviewService()
    monkeypatch.setattr(topic_review, "mine_topic_terms_from_content", fake_mine)
    monkeypatch.setattr(
        service,
        "list_term_candidates",
        lambda session, *, limit: [
            {
                "id": 9,
                "term": "福沢祐巳",
                "status": TopicTermStatus.PENDING.value,
                "limit": limit,
            }
        ],
    )

    result = service.mine_content_term_candidates(db, limit=5)

    assert observed == {"session": db, "top_k": 5}
    assert result == {
        "run": {"profile": "content-term-mining-v3", "new_candidates": 1},
        "items": [{"id": 9, "term": "福沢祐巳", "status": "pending", "limit": 5}],
    }


def test_review_queue_serializes_reviewable_candidates() -> None:
    url, url_state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        topic_score=80,
        uncertainty=20,
        score=70,
    )
    suppressed, suppressed_state = _url(
        11, "https://example.com/spam", path="/spam", topic_score=90
    )
    suppressed_state.suppression_reason = "review-irrelevant"
    domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com")
    db = _Db(
        {
            (GetUrl, GetUrlState, TopicPageLabelRecord, FullDomain, ApexDomain): [
                (url, url_state, None, domain, apex),
                (suppressed, suppressed_state, None, domain, apex),
            ]
        }
    )

    result = TopicReviewService().review_queue(db, limit=5)

    assert result == {
        "items": [
            {
                "url_id": 10,
                "url": "https://example.com/topic",
                "topic_hit_score": 80,
                "topic_uncertainty_score": 20,
                "priority_score": 70,
                "review_reason": "high-topic",
            }
        ],
        "has_more": False,
        "next_cursor": None,
    }


def test_record_page_label_applies_label_to_url_suppression_and_scores() -> None:
    _url_row, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        topic_score=80,
        uncertainty=20,
        score=70,
    )
    db = _Db({(GetUrlState,): [state]})
    service = TopicReviewService()

    service.record_page_label(
        db, url_id=10, label=TopicPageLabel.IRRELEVANT, reviewer="alice", evidence=None
    )
    assert state.suppression_reason == "review-irrelevant"

    service.record_page_label(
        db, url_id=10, label=TopicPageLabel.STRONG, reviewer="alice", evidence=None
    )
    assert state.suppression_reason is None
    assert (state.score, state.topic_score, state.uncertainty) == (100, 100, 0)

    service.record_page_label(
        db, url_id=10, label=TopicPageLabel.WEAK, reviewer="alice", evidence=None
    )
    assert (state.score, state.topic_score, state.uncertainty) == (40, 40, 60)
    assert len(db.added) == 3
    assert db.committed is True


def test_record_page_label_fails_closed_when_url_state_is_missing() -> None:
    db = _Db({})

    with pytest.raises(RuntimeError, match="missing its 1:1 state row"):
        TopicReviewService().record_page_label(
            db,
            url_id=10,
            label=TopicPageLabel.STRONG,
            reviewer="alice",
            evidence=None,
        )

    assert db.added == []
    assert db.committed is False


def _url(
    url_id: int,
    original_url: str,
    *,
    path: str,
    topic_score: int = 0,
    uncertainty: int = 100,
    score: int = 0,
) -> tuple[GetUrl, GetUrlState]:
    url = GetUrl(
        id=url_id,
        is_https=True,
        full_domain_id=1,
        path_digest=path_digest(path),
        path=path,
    )
    state = GetUrlState(
        url_id=url_id,
        score=score,
        topic_score=topic_score,
        uncertainty=uncertainty,
    )
    return url, state


class _Query:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def join(self, *_args):
        return self

    def outerjoin(self, *_args):
        return self

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def limit(self, _limit):
        return self

    def all(self):
        return self.rows

    def one_or_none(self):
        return self.rows[0] if self.rows else None


class _Db:
    def __init__(self, rows_by_query: dict[tuple[object, ...], list[object]]) -> None:
        self.rows_by_query = rows_by_query
        self.added: list[object] = []
        self.committed = False

    def query(self, *models: object) -> _Query:
        return _Query(self.rows_by_query.get(models, []))

    def add(self, row: object) -> None:
        self.added.append(row)

    def commit(self) -> None:
        self.committed = True
