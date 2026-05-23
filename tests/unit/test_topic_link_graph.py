from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from webarchiver.db.models import ApexDomain, FullDomain, TopicLinkEdge, Url
from webarchiver.graph.topic_link_edges import (
    build_topic_graph_feature_snapshot,
    build_topic_graph_host_domain_feature_profile,
    build_topic_link_arc_stream,
    topic_link_graph_compression_capacity_plan,
)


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


def test_build_topic_graph_host_domain_feature_profile_summarizes_aggregates_without_raw_keys() -> None:
    db = _ModelFakeDb(
        {
            TopicLinkEdge: [
                _edge(source_url_id=10, target_url_id=20, observation_count=3, max_topic_score=91),
                _edge(source_url_id=11, target_url_id=20, observation_count=1, max_topic_score=55),
                _edge(source_url_id=10, target_url_id=21, observation_count=2, max_topic_score=70),
                _edge(source_url_id=99, target_url_id=20, observation_count=1, max_topic_score=5),
            ],
            Url: [
                SimpleNamespace(id=10, full_domain_id=100, original_url="https://www.source.example/a"),
                SimpleNamespace(id=11, full_domain_id=101, original_url="https://blog.source.example/b"),
                SimpleNamespace(id=20, full_domain_id=200, original_url="https://target.example/c"),
                SimpleNamespace(id=21, full_domain_id=201, original_url="https://cdn.target.example/d"),
            ],
            FullDomain: [
                SimpleNamespace(id=100, apex_domain_id=1000, subdomain="www"),
                SimpleNamespace(id=101, apex_domain_id=1000, subdomain="blog"),
                SimpleNamespace(id=200, apex_domain_id=2000, subdomain=None),
                SimpleNamespace(id=201, apex_domain_id=2000, subdomain="cdn"),
            ],
            ApexDomain: [
                SimpleNamespace(id=1000, apex_hostname="source.example"),
                SimpleNamespace(id=2000, apex_hostname="target.example"),
            ],
        }
    )

    result = build_topic_graph_host_domain_feature_profile(db, limit=3)

    assert result["profile"] == "commoncrawl-inspired-topic-link-host-domain-feature-profile-v1"
    assert result["source"] == "topic_link_edges_plus_url_domain_metadata"
    assert result["limit"] == 3
    assert result["truncated"] is True
    assert result["edge_count"] == 3
    assert result["usable_edge_count"] == 3
    assert result["missing_url_metadata_edge_count"] == 0
    assert result["host_vertex_count"] == 4
    assert result["domain_vertex_count"] == 2
    assert result["observation_count_total"] == 6
    assert result["max_topic_score"] == 91
    assert result["host_target_fan_in"] == [
        {
            "host_hash_prefix": "0a9e2ee8f198a37e",
            "in_degree": 2,
            "out_degree": 0,
            "observation_count": 4,
            "max_topic_score": 91,
        },
        {
            "host_hash_prefix": "9e96fcecec2fa932",
            "in_degree": 1,
            "out_degree": 0,
            "observation_count": 2,
            "max_topic_score": 70,
        },
        {
            "host_hash_prefix": "be71a82aa25493f3",
            "in_degree": 0,
            "out_degree": 2,
            "observation_count": 5,
            "max_topic_score": 91,
        },
        {
            "host_hash_prefix": "53ee9705298bc09d",
            "in_degree": 0,
            "out_degree": 1,
            "observation_count": 1,
            "max_topic_score": 55,
        },
    ]
    assert result["domain_target_fan_in"] == [
        {
            "domain_hash_prefix": "0a9e2ee8f198a37e",
            "in_degree": 3,
            "out_degree": 0,
            "observation_count": 6,
            "max_topic_score": 91,
        },
        {
            "domain_hash_prefix": "2dec16428463ee7e",
            "in_degree": 0,
            "out_degree": 3,
            "observation_count": 6,
            "max_topic_score": 91,
        },
    ]
    assert result["feature_output_schema"] == {
        "host_features": ["host_hash_prefix", "in_degree", "out_degree", "observation_count", "max_topic_score"],
        "domain_features": ["domain_hash_prefix", "in_degree", "out_degree", "observation_count", "max_topic_score"],
        "aggregate_key_hash": "sha256_16_hex_prefix",
        "raw_url_persisted": False,
        "raw_host_persisted": False,
        "raw_domain_persisted": False,
    }
    assert result["frontier_learning_contract"]["hot_path_graph_traversal"] is False
    assert "not_live_frontier_ranking" in result["limitations"]
    dumped = repr(result)
    assert "source.example" not in dumped
    assert "target.example" not in dumped
    assert "https://" not in dumped
    assert db.queries[TopicLinkEdge].limit_value == 4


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


def test_topic_link_graph_compression_capacity_plan_estimates_naive_varint_and_webgraph() -> None:
    result = topic_link_graph_compression_capacity_plan(
        expected_url_id_count=1_000_000,
        expected_arc_count=100_000_000,
        naive_row_bytes=64,
        varint_arc_bytes=6,
        webgraph_arc_bits=4,
        vertex_index_row_bytes=16,
        shard_count=32,
    )

    assert result["profile"] == "webgraph-inspired-topic-link-graph-compression-capacity-plan-v1"
    assert result["source"] == "graph.topic_link_edges.topic_link_graph_compression_capacity_plan"
    assert result["compression_model"] == "naive_row_versus_varint_delta_arc_stream_versus_webgraph_bv"
    assert result["expected_url_id_count"] == 1_000_000
    assert result["expected_arc_count"] == 100_000_000
    assert result["average_out_degree"] == 100.0

    naive = result["naive_representation"]
    assert naive["row_bytes"] == 64
    assert naive["total_bytes"] == 6_400_000_000
    assert naive["raw_url_persisted"] is False
    assert "source_url_id" in naive["row_shape"]
    assert "last_scorer_version_prefix" in naive["row_shape"]

    varint = result["varint_delta_arc_stream"]
    assert varint["bytes_per_arc"] == 6
    assert varint["total_bytes"] == 600_000_000
    assert varint["estimated_savings_rate_vs_naive"] == 0.906
    assert varint["estimated_savings_bytes_vs_naive"] == 5_800_000_000
    assert varint["stream_profile"] == "webgraph-inspired-topic-link-arc-stream-v1"

    webgraph = result["webgraph_bv_succinct"]
    assert webgraph["bits_per_arc"] == 4
    assert webgraph["total_bits"] == 400_000_000
    assert webgraph["total_bytes"] == 50_000_000
    assert webgraph["estimated_savings_rate_vs_naive"] == 0.992
    assert webgraph["estimated_savings_bytes_vs_naive"] == 6_350_000_000

    vertex_index = result["vertex_index"]
    assert vertex_index["row_count"] == 1_000_000
    assert vertex_index["row_bytes"] == 16
    assert vertex_index["total_bytes"] == 16_000_000
    assert vertex_index["raw_url_persisted"] is False

    contract = result["compression_layer_contract"]
    assert contract["live_frontier_runtime_uses"] == (
        "naive_orm_rows_or_precomputed_compact_features"
    )
    assert contract["webgraph_bv_for"].startswith("very_long_term_cold_compressed_arc_archive")

    sharding = result["sharding"]
    assert sharding["shard_count"] == 32
    assert sharding["partition_key"] == "source_url_id_hash_prefix"
    assert sharding["webgraph_bytes_per_shard"] == 1_562_500
    assert sharding["vertex_index_bytes_per_shard"] == 500_000

    complement = result["complement_with"]
    assert complement["topic_link_arc_stream"].startswith("keyset_paged_compact_arc_stream")
    assert complement["common_crawl_webgraphs"] == "host_and_domain_aggregate_web_graph_snapshot_export"

    limitations = result["limitations"]
    assert "capacity_plan_only" in limitations
    assert "not_runtime_compressor" in limitations
    assert "not_webgraph_runtime" in limitations
    assert "not_pagerank" in limitations
    assert "not_arc_stream_writer" in limitations
    assert "not_vertex_index_writer" in limitations
    assert "raw_urls_not_returned" in limitations
    assert "raw_arcs_not_returned" in limitations


def test_topic_link_graph_compression_capacity_plan_rejects_invalid_inputs() -> None:
    invalid_kwargs = [
        {"expected_url_id_count": 0},
        {"expected_arc_count": 0},
        {"naive_row_bytes": 0},
        {"varint_arc_bytes": 0},
        {"webgraph_arc_bits": 0},
        {"vertex_index_row_bytes": 0},
        {"shard_count": 0},
        {"expected_url_id_count": 200_000_000, "expected_arc_count": 100_000_000},
    ]

    for kwargs in invalid_kwargs:
        try:
            topic_link_graph_compression_capacity_plan(**kwargs)
        except ValueError:
            continue
        raise AssertionError(f"expected ValueError for {kwargs}")
