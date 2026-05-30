from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from webarchiver.db.models import ApexDomain, FullDomain, TopicLinkEdge, Url
from webarchiver.graph.topic_link_edges import build_topic_graph_feature_snapshot, build_topic_link_arc_stream


class _RowsQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows
        self.filter_args: list[object] = []
        self.order_by_args: tuple[object, ...] = ()
        self.limit_value: int | None = None

    def filter(self, *args: object) -> "_RowsQuery":
        self.filter_args.extend(args)
        return self

    def order_by(self, *args: object) -> "_RowsQuery":
        self.order_by_args = args
        return self

    def limit(self, value: int) -> "_RowsQuery":
        self.limit_value = value
        return self

    def all(self) -> list[object]:
        if self.limit_value is None:
            return self._rows
        return self._rows[: self.limit_value]


class _FakeDb:
    def __init__(self, rows: list[object]) -> None:
        self.query_obj = _RowsQuery(rows)

    def query(self, model: type) -> _RowsQuery:
        assert model is TopicLinkEdge
        return self.query_obj


class _ModelFakeDb:
    def __init__(self, rows_by_model: dict[type, list[object]]) -> None:
        self.rows_by_model = rows_by_model
        self.queries: dict[type, _RowsQuery] = {}

    def query(self, model: type) -> _RowsQuery:
        query = _RowsQuery(self.rows_by_model.get(model, []))
        self.queries[model] = query
        return query


def test_build_topic_link_arc_stream_returns_bounded_integer_arcs_without_urls() -> None:
    observed_at = datetime(2026, 5, 19, 9, 0, tzinfo=UTC)
    db = _FakeDb(
        [
            _edge(
                source_url_id=10,
                target_url_id=20,
                observation_count=3,
                last_topic_score=72,
                max_topic_score=91,
                last_scorer_version="topic-link-scorer-v2",
                last_observed_at=observed_at,
                source_url="https://source.example/a",
                target_url="https://target.example/b",
            ),
            _edge(source_url_id=10, target_url_id=21, observation_count=1),
        ]
    )

    result = build_topic_link_arc_stream(db, limit=1)

    assert result == {
        "profile": "webgraph-inspired-topic-link-arc-stream-v1",
        "source": "topic_link_edges",
        "ordering": "source_url_id,target_url_id",
        "limit": 1,
        "truncated": True,
        "next_cursor": {"source_url_id": 10, "target_url_id": 20},
        "arcs": [
            {
                "source_url_id": 10,
                "target_url_id": 20,
                "observation_count": 3,
                "last_topic_score": 72,
                "max_topic_score": 91,
                "last_scorer_version": "topic-link-scorer-v2",
                "last_observed_at": "2026-05-19T09:00:00+00:00",
            }
        ],
    }
    assert "source.example" not in repr(result)
    assert "target.example" not in repr(result)
    assert db.query_obj.limit_value == 2
    assert [arg.name for arg in db.query_obj.order_by_args] == ["source_url_id", "target_url_id"]


def test_build_topic_link_arc_stream_uses_keyset_cursor() -> None:
    db = _FakeDb([_edge(source_url_id=10, target_url_id=22, observation_count=1)])

    result = build_topic_link_arc_stream(
        db,
        limit=500,
        after_source_url_id=10,
        after_target_url_id=21,
    )

    assert result["truncated"] is False
    assert result["next_cursor"] is None
    assert db.query_obj.limit_value == 501
    filter_text = "\n".join(str(arg) for arg in db.query_obj.filter_args)
    assert "topic_link_edges.source_url_id > :source_url_id_1" in filter_text
    assert "topic_link_edges.source_url_id =" in filter_text
    assert "topic_link_edges.target_url_id > :target_url_id_1" in filter_text


def test_build_topic_link_arc_stream_caps_unbounded_limits() -> None:
    db = _FakeDb([_edge(source_url_id=1, target_url_id=2, observation_count=1)])

    result = build_topic_link_arc_stream(db, limit=1_000_000)

    assert result["limit"] == 10000
    assert db.query_obj.limit_value == 10001


def test_build_topic_graph_feature_snapshot_summarizes_bounded_graph_without_urls() -> None:
    db = _FakeDb(
        [
            _edge(source_url_id=10, target_url_id=20, observation_count=3, max_topic_score=91),
            _edge(source_url_id=11, target_url_id=20, observation_count=1, max_topic_score=55),
            _edge(source_url_id=10, target_url_id=21, observation_count=2, max_topic_score=70),
            _edge(source_url_id=12, target_url_id=22, observation_count=1, max_topic_score=10),
        ]
    )

    result = build_topic_graph_feature_snapshot(db, limit=3)

    assert result == {
        "profile": "graphx-inspired-topic-link-graph-feature-snapshot-v1",
        "source": "topic_link_edges",
        "limit": 3,
        "truncated": True,
        "edge_count": 3,
        "vertex_count": 4,
        "source_vertex_count": 2,
        "target_vertex_count": 2,
        "observation_count_total": 6,
        "max_topic_score": 91,
        "target_fan_in_limit": 10,
        "target_fan_in_count": 2,
        "target_fan_in_total_count": 2,
        "target_fan_in_truncated": False,
        "target_fan_in": [
            {
                "target_url_id": 20,
                "in_degree": 2,
                "observation_count": 4,
                "max_topic_score": 91,
            },
            {
                "target_url_id": 21,
                "in_degree": 1,
                "observation_count": 2,
                "max_topic_score": 70,
            },
        ],
        "source_fan_out_limit": 10,
        "source_fan_out_count": 2,
        "source_fan_out_total_count": 2,
        "source_fan_out_truncated": False,
        "source_fan_out": [
            {
                "source_url_id": 10,
                "out_degree": 2,
                "observation_count": 5,
                "max_topic_score": 91,
            },
            {
                "source_url_id": 11,
                "out_degree": 1,
                "observation_count": 1,
                "max_topic_score": 55,
            },
        ],
        "feature_output_schema": {
            "target_features": ["in_degree", "observation_count", "max_topic_score"],
            "source_features": ["out_degree", "observation_count", "max_topic_score"],
            "raw_url_persisted": False,
        },
        "limitations": [
            "bounded_snapshot_only",
            "not_spark_graphx_runtime",
            "not_pagerank",
            "not_connected_components",
            "not_live_frontier_ranking",
            "raw_urls_not_returned",
        ],
    }
    assert "source.example" not in repr(result)
    assert "target.example" not in repr(result)
    assert db.query_obj.limit_value == 4




def _edge(
    *,
    source_url_id: int,
    target_url_id: int,
    observation_count: int,
    last_topic_score: int | None = None,
    max_topic_score: int | None = None,
    last_scorer_version: str | None = None,
    last_observed_at: datetime | None = None,
    source_url: str | None = None,
    target_url: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        source_url_id=source_url_id,
        target_url_id=target_url_id,
        observation_count=observation_count,
        last_topic_score=last_topic_score,
        max_topic_score=max_topic_score,
        last_scorer_version=last_scorer_version,
        last_observed_at=last_observed_at,
        source_url=source_url,
        target_url=target_url,
    )

