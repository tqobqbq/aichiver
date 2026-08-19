from __future__ import annotations

import pytest

from aichiver.application.learning import review as topic_review

from aichiver.application.learning.review_payloads import label_studio_url_id

from aichiver.application.learning.review import TopicReviewService

from aichiver.db.enums import TopicPageLabel, TopicTermStatus

from aichiver.db.models import ApexDomain, FullDomain, GetUrl, GetUrlState

from aichiver.integer_limits import SIGNED_INT32_MAX

from aichiver.url_identity import path_digest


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
            (GetUrl, GetUrlState, FullDomain, ApexDomain): [
                (url, url_state, domain, apex),
                (suppressed, suppressed_state, domain, apex),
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
    assert state.score_version == 0

    service.record_page_label(
        db, url_id=10, label=TopicPageLabel.STRONG, reviewer="alice", evidence=None
    )
    assert state.suppression_reason is None
    assert (state.score, state.topic_score, state.uncertainty) == (100, 100, 0)
    assert state.score_version == 1

    service.record_page_label(
        db, url_id=10, label=TopicPageLabel.WEAK, reviewer="alice", evidence=None
    )
    assert (state.score, state.topic_score, state.uncertainty) == (40, 40, 60)
    assert state.score_version == 2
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


def test_score_label_fails_before_mutation_when_version_is_exhausted() -> None:
    _url_row, state = _url(
        10,
        "https://example.com/topic",
        path="/topic",
        topic_score=80,
        uncertainty=20,
        score=70,
    )
    state.score_version = SIGNED_INT32_MAX
    db = _Db({(GetUrlState,): [state]})

    with pytest.raises(RuntimeError, match="exhausted score_version"):
        TopicReviewService().record_page_label(
            db,
            url_id=10,
            label=TopicPageLabel.STRONG,
            reviewer="alice",
            evidence=None,
        )

    assert (state.score, state.topic_score, state.uncertainty) == (70, 80, 20)
    assert state.suppression_reason is None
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
        score_version=0,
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

    def populate_existing(self):
        return self

    def with_for_update(self):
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
