from __future__ import annotations

from webarchiver.application.topic_active_learning import (
    select_candidates,
    topic_score_bucket,
)
from webarchiver.db.enums import TopicPageLabel
from webarchiver.db.models import (
    ApexDomain,
    FullDomain,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
)
from webarchiver.url_identity import path_digest


def test_select_candidates_filters_labeled_urls_and_keeps_payload_compact() -> None:
    uncertain, uncertain_state = _url(
        1, "https://example.com/uncertain", topic_score=49, uncertainty=92, score=49
    )
    boundary, boundary_state = _url(
        2, "https://example.com/boundary", topic_score=60, uncertainty=40, score=80
    )
    labeled, labeled_state = _url(
        3, "https://example.com/labeled", topic_score=80, uncertainty=90, score=80
    )
    confident, confident_state = _url(
        4, "https://example.com/confident", topic_score=95, uncertainty=10, score=90
    )
    domain = FullDomain(id=1, apex_domain_id=1, subdomain=None)
    apex = ApexDomain(id=1, apex_hostname="example.com")
    db = _Db(
        {
            (GetUrl, GetUrlState, FullDomain, ApexDomain): [
                (uncertain, uncertain_state, domain, apex),
                (boundary, boundary_state, domain, apex),
                (labeled, labeled_state, domain, apex),
                (confident, confident_state, domain, apex),
            ],
            (TopicPageLabelRecord,): [
                TopicPageLabelRecord(url_id=3, label=TopicPageLabel.STRONG)
            ],
        }
    )

    result = select_candidates(db, limit=2, candidate_pool_limit=10)

    assert result["source"] == "urls"
    assert result["returned_count"] == 2
    # uncertain(49+92+39=180) outranks boundary(80+40+30=150); labeled + confident are excluded
    assert [item["url_id"] for item in result["items"]] == [1, 2]
    assert result["reason_counts"] == {"uncertain_topic_score": 2}
    assert "https://" not in str(result)
    assert db.queries == [
        (GetUrl, GetUrlState, FullDomain, ApexDomain),
        (TopicPageLabelRecord,),
    ]


def test_topic_score_bucket_is_stable() -> None:
    assert [topic_score_bucket(score) for score in (0, 20, 40, 60, 80)] == [
        "0-19",
        "20-39",
        "40-59",
        "60-79",
        "80-100",
    ]


def _url(
    url_id: int,
    original_url: str,
    *,
    topic_score: int,
    uncertainty: int,
    score: int,
) -> tuple[GetUrl, GetUrlState]:
    url = GetUrl(
        id=url_id,
        is_https=True,
        full_domain_id=1,
        path=original_url.removeprefix("https://example.com"),
        path_digest=path_digest(original_url.removeprefix("https://example.com")),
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

    def filter(self, *_args):
        return self

    def order_by(self, *_args):
        return self

    def limit(self, _limit):
        return self

    def all(self):
        return self.rows


class _Db:
    def __init__(self, rows_by_query: dict[tuple[object, ...], list[object]]) -> None:
        self.rows_by_query = rows_by_query
        self.queries: list[tuple[object, ...]] = []

    def query(self, *models: object) -> _Query:
        self.queries.append(models)
        return _Query(self.rows_by_query.get(models, []))
