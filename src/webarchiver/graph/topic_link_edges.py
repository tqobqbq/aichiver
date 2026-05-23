from __future__ import annotations

import math
from hashlib import sha256

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, FullDomain, TopicLinkEdge, Url

TOPIC_LINK_ARC_STREAM_PROFILE = "webgraph-inspired-topic-link-arc-stream-v1"
TOPIC_GRAPH_FEATURE_SNAPSHOT_PROFILE = "graphx-inspired-topic-link-graph-feature-snapshot-v1"
TOPIC_GRAPH_HOST_DOMAIN_FEATURE_PROFILE = "commoncrawl-inspired-topic-link-host-domain-feature-profile-v1"
TOPIC_LINK_GRAPH_COMPRESSION_CAPACITY_PLAN_PROFILE = (
    "webgraph-inspired-topic-link-graph-compression-capacity-plan-v1"
)
DEFAULT_TOPIC_LINK_ARC_STREAM_LIMIT = 1000
MAX_TOPIC_LINK_ARC_STREAM_LIMIT = 10000
TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT = 10


def build_topic_link_arc_stream(
    db: Session,
    *,
    limit: int = DEFAULT_TOPIC_LINK_ARC_STREAM_LIMIT,
    after_source_url_id: int | None = None,
    after_target_url_id: int | None = None,
) -> dict[str, object]:
    """Return a bounded, keyset-paginated stream descriptor for compact link arcs."""
    bounded_limit = min(MAX_TOPIC_LINK_ARC_STREAM_LIMIT, max(1, int(limit)))
    query = db.query(TopicLinkEdge)
    if after_source_url_id is not None and after_target_url_id is not None:
        query = query.filter(
            or_(
                TopicLinkEdge.source_url_id > after_source_url_id,
                and_(
                    TopicLinkEdge.source_url_id == after_source_url_id,
                    TopicLinkEdge.target_url_id > after_target_url_id,
                ),
            )
        )
    rows = (
        query.order_by(TopicLinkEdge.source_url_id, TopicLinkEdge.target_url_id)
        .limit(bounded_limit + 1)
        .all()
    )
    truncated = len(rows) > bounded_limit
    visible_rows = rows[:bounded_limit]
    next_cursor = None
    if truncated and visible_rows:
        last = visible_rows[-1]
        next_cursor = {
            "source_url_id": last.source_url_id,
            "target_url_id": last.target_url_id,
        }
    return {
        "profile": TOPIC_LINK_ARC_STREAM_PROFILE,
        "source": "topic_link_edges",
        "ordering": "source_url_id,target_url_id",
        "limit": bounded_limit,
        "truncated": truncated,
        "next_cursor": next_cursor,
        "arcs": [_serialize_topic_link_arc(row) for row in visible_rows],
    }


def build_topic_graph_feature_snapshot(
    db: Session,
    *,
    limit: int = DEFAULT_TOPIC_LINK_ARC_STREAM_LIMIT,
) -> dict[str, object]:
    """Return bounded graph-feature evidence derived from compact URL-ID arcs."""
    bounded_limit = min(MAX_TOPIC_LINK_ARC_STREAM_LIMIT, max(1, int(limit)))
    rows = (
        db.query(TopicLinkEdge)
        .order_by(TopicLinkEdge.source_url_id, TopicLinkEdge.target_url_id)
        .limit(bounded_limit + 1)
        .all()
    )
    truncated = len(rows) > bounded_limit
    visible_rows = rows[:bounded_limit]
    source_features: dict[int, dict[str, int]] = {}
    target_features: dict[int, dict[str, int]] = {}
    vertices: set[int] = set()
    observation_count_total = 0
    observed_max_topic_score: int | None = None
    for row in visible_rows:
        source_url_id = int(row.source_url_id)
        target_url_id = int(row.target_url_id)
        observation_count = int(row.observation_count or 0)
        max_topic_score = int(row.max_topic_score) if row.max_topic_score is not None else 0
        vertices.add(source_url_id)
        vertices.add(target_url_id)
        observation_count_total += observation_count
        observed_max_topic_score = (
            max_topic_score
            if observed_max_topic_score is None
            else max(observed_max_topic_score, max_topic_score)
        )
        source = source_features.setdefault(
            source_url_id,
            {"source_url_id": source_url_id, "out_degree": 0, "observation_count": 0, "max_topic_score": 0},
        )
        source["out_degree"] += 1
        source["observation_count"] += observation_count
        source["max_topic_score"] = max(int(source["max_topic_score"]), max_topic_score)
        target = target_features.setdefault(
            target_url_id,
            {"target_url_id": target_url_id, "in_degree": 0, "observation_count": 0, "max_topic_score": 0},
        )
        target["in_degree"] += 1
        target["observation_count"] += observation_count
        target["max_topic_score"] = max(int(target["max_topic_score"]), max_topic_score)

    target_fan_in = _top_graph_feature_rows(target_features.values(), degree_key="in_degree")
    source_fan_out = _top_graph_feature_rows(source_features.values(), degree_key="out_degree")
    return {
        "profile": TOPIC_GRAPH_FEATURE_SNAPSHOT_PROFILE,
        "source": "topic_link_edges",
        "limit": bounded_limit,
        "truncated": truncated,
        "edge_count": len(visible_rows),
        "vertex_count": len(vertices),
        "source_vertex_count": len(source_features),
        "target_vertex_count": len(target_features),
        "observation_count_total": observation_count_total,
        "max_topic_score": observed_max_topic_score,
        "target_fan_in_limit": TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT,
        "target_fan_in_count": len(target_fan_in),
        "target_fan_in_total_count": len(target_features),
        "target_fan_in_truncated": len(target_features) > TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT,
        "target_fan_in": target_fan_in,
        "source_fan_out_limit": TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT,
        "source_fan_out_count": len(source_fan_out),
        "source_fan_out_total_count": len(source_features),
        "source_fan_out_truncated": len(source_features) > TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT,
        "source_fan_out": source_fan_out,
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


def build_topic_graph_host_domain_feature_profile(
    db: Session,
    *,
    limit: int = DEFAULT_TOPIC_LINK_ARC_STREAM_LIMIT,
) -> dict[str, object]:
    """Return bounded host/domain aggregate graph features without exposing URLs."""
    bounded_limit = min(MAX_TOPIC_LINK_ARC_STREAM_LIMIT, max(1, int(limit)))
    rows = (
        db.query(TopicLinkEdge)
        .order_by(TopicLinkEdge.source_url_id, TopicLinkEdge.target_url_id)
        .limit(bounded_limit + 1)
        .all()
    )
    truncated = len(rows) > bounded_limit
    visible_rows = rows[:bounded_limit]
    url_ids = sorted(
        {
            int(url_id)
            for row in visible_rows
            for url_id in (getattr(row, "source_url_id", None), getattr(row, "target_url_id", None))
            if isinstance(url_id, int) and not isinstance(url_id, bool)
        }
    )
    url_rows = (
        db.query(Url).filter(Url.id.in_(url_ids), Url.is_deleted.is_(False)).all()
        if url_ids
        else []
    )
    full_domain_ids = sorted(
        {
            int(getattr(url, "full_domain_id", 0) or 0)
            for url in url_rows
            if isinstance(getattr(url, "full_domain_id", None), int)
            and not isinstance(getattr(url, "full_domain_id", None), bool)
        }
    )
    full_domain_rows = (
        db.query(FullDomain).filter(FullDomain.id.in_(full_domain_ids), FullDomain.is_deleted.is_(False)).all()
        if full_domain_ids
        else []
    )
    apex_domain_ids = sorted(
        {
            int(getattr(domain, "apex_domain_id", 0) or 0)
            for domain in full_domain_rows
            if isinstance(getattr(domain, "apex_domain_id", None), int)
            and not isinstance(getattr(domain, "apex_domain_id", None), bool)
        }
    )
    apex_domain_rows = (
        db.query(ApexDomain).filter(ApexDomain.id.in_(apex_domain_ids), ApexDomain.is_deleted.is_(False)).all()
        if apex_domain_ids
        else []
    )
    urls_by_id = {int(getattr(url, "id", 0) or 0): url for url in url_rows}
    full_domains_by_id = {int(getattr(domain, "id", 0) or 0): domain for domain in full_domain_rows}
    apex_domains_by_id = {int(getattr(domain, "id", 0) or 0): domain for domain in apex_domain_rows}

    host_features: dict[str, dict[str, object]] = {}
    domain_features: dict[str, dict[str, object]] = {}
    missing_url_metadata_edge_count = 0
    observation_count_total = 0
    max_topic_score: int | None = None
    for row in visible_rows:
        observation_count = max(0, int(getattr(row, "observation_count", 0) or 0))
        row_max_topic_score = int(getattr(row, "max_topic_score", 0) or 0)
        observation_count_total += observation_count
        max_topic_score = row_max_topic_score if max_topic_score is None else max(max_topic_score, row_max_topic_score)
        source_keys = _url_graph_aggregate_keys(
            urls_by_id.get(int(getattr(row, "source_url_id", 0) or 0)),
            full_domains_by_id,
            apex_domains_by_id,
        )
        target_keys = _url_graph_aggregate_keys(
            urls_by_id.get(int(getattr(row, "target_url_id", 0) or 0)),
            full_domains_by_id,
            apex_domains_by_id,
        )
        if source_keys is None or target_keys is None:
            missing_url_metadata_edge_count += 1
            continue
        source_host, source_domain = source_keys
        target_host, target_domain = target_keys
        _record_graph_aggregate_edge(
            host_features,
            source_host,
            target_host,
            observation_count,
            row_max_topic_score,
            hash_field="host_hash_prefix",
        )
        _record_graph_aggregate_edge(
            domain_features,
            source_domain,
            target_domain,
            observation_count,
            row_max_topic_score,
            hash_field="domain_hash_prefix",
        )

    usable_edge_count = len(visible_rows) - missing_url_metadata_edge_count
    return {
        "profile": TOPIC_GRAPH_HOST_DOMAIN_FEATURE_PROFILE,
        "source": "topic_link_edges_plus_url_domain_metadata",
        "limit": bounded_limit,
        "truncated": truncated,
        "edge_count": len(visible_rows),
        "usable_edge_count": usable_edge_count,
        "missing_url_metadata_edge_count": missing_url_metadata_edge_count,
        "host_vertex_count": len(host_features),
        "domain_vertex_count": len(domain_features),
        "observation_count_total": observation_count_total,
        "max_topic_score": max_topic_score,
        "host_target_fan_in_limit": TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT,
        "host_target_fan_in": _top_aggregate_feature_rows(host_features.values(), degree_key="in_degree"),
        "host_source_fan_out_limit": TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT,
        "host_source_fan_out": _top_aggregate_feature_rows(host_features.values(), degree_key="out_degree"),
        "domain_target_fan_in_limit": TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT,
        "domain_target_fan_in": _top_aggregate_feature_rows(domain_features.values(), degree_key="in_degree"),
        "domain_source_fan_out_limit": TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT,
        "domain_source_fan_out": _top_aggregate_feature_rows(domain_features.values(), degree_key="out_degree"),
        "feature_output_schema": {
            "host_features": ["host_hash_prefix", "in_degree", "out_degree", "observation_count", "max_topic_score"],
            "domain_features": ["domain_hash_prefix", "in_degree", "out_degree", "observation_count", "max_topic_score"],
            "aggregate_key_hash": "sha256_16_hex_prefix",
            "raw_url_persisted": False,
            "raw_host_persisted": False,
            "raw_domain_persisted": False,
        },
        "frontier_learning_contract": {
            "feature_version_source": "offline_topic_link_host_domain_graph_snapshot",
            "ranking_feature_boundary": "precomputed_compact_host_domain_graph_features_only",
            "hot_path_graph_traversal": False,
            "url_level_edge_stream_source": TOPIC_LINK_ARC_STREAM_PROFILE,
            "future_features": ["host_in_degree", "host_out_degree", "domain_in_degree", "domain_out_degree"],
        },
        "limitations": [
            "bounded_snapshot_only",
            "metadata_only",
            "not_persisted_host_domain_graph_table",
            "not_pagerank",
            "not_harmonic_centrality",
            "not_connected_components",
            "not_live_frontier_ranking",
            "not_strategy_activation",
            "raw_urls_not_returned",
            "raw_hosts_not_returned",
            "raw_domains_not_returned",
        ],
    }


def _top_graph_feature_rows(rows: object, *, degree_key: str) -> list[dict[str, int]]:
    return sorted(
        [dict(row) for row in rows],
        key=lambda row: (
            -int(row.get(degree_key, 0)),
            -int(row.get("observation_count", 0)),
            int(row.get("target_url_id", row.get("source_url_id", 0))),
        ),
    )[:TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT]


def _top_aggregate_feature_rows(rows: object, *, degree_key: str) -> list[dict[str, object]]:
    return sorted(
        [dict(row) for row in rows],
        key=lambda row: (
            -int(row.get(degree_key, 0)),
            -int(row.get("observation_count", 0)),
            str(row.get("host_hash_prefix", row.get("domain_hash_prefix", ""))),
        ),
    )[:TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT]


def _url_graph_aggregate_keys(
    url: object | None,
    full_domains_by_id: dict[int, object],
    apex_domains_by_id: dict[int, object],
) -> tuple[str, str] | None:
    if url is None:
        return None
    full_domain = full_domains_by_id.get(int(getattr(url, "full_domain_id", 0) or 0))
    if full_domain is None:
        return None
    apex_domain = apex_domains_by_id.get(int(getattr(full_domain, "apex_domain_id", 0) or 0))
    apex_hostname = str(getattr(apex_domain, "apex_hostname", "") or "").strip().lower() if apex_domain else ""
    if not apex_hostname:
        return None
    subdomain = str(getattr(full_domain, "subdomain", "") or "").strip().lower()
    host = f"{subdomain}.{apex_hostname}" if subdomain else apex_hostname
    return host, apex_hostname


def _record_graph_aggregate_edge(
    features: dict[str, dict[str, object]],
    source_key: str,
    target_key: str,
    observation_count: int,
    max_topic_score: int,
    *,
    hash_field: str,
) -> None:
    source = features.setdefault(source_key, _new_aggregate_feature(source_key, hash_field=hash_field))
    target = features.setdefault(target_key, _new_aggregate_feature(target_key, hash_field=hash_field))
    source["out_degree"] = int(source["out_degree"]) + 1
    source["observation_count"] = int(source["observation_count"]) + observation_count
    source["max_topic_score"] = max(int(source["max_topic_score"]), max_topic_score)
    target["in_degree"] = int(target["in_degree"]) + 1
    target["observation_count"] = int(target["observation_count"]) + observation_count
    target["max_topic_score"] = max(int(target["max_topic_score"]), max_topic_score)


def _new_aggregate_feature(key: str, *, hash_field: str) -> dict[str, object]:
    key_hash_prefix = sha256(key.encode("utf-8")).hexdigest()[:16]
    return {
        hash_field: key_hash_prefix,
        "in_degree": 0,
        "out_degree": 0,
        "observation_count": 0,
        "max_topic_score": 0,
    }


def topic_link_graph_compression_capacity_plan(
    *,
    expected_url_id_count: int = 1_000_000_000,
    expected_arc_count: int = 100_000_000_000,
    naive_row_bytes: int = 64,
    varint_arc_bytes: int = 6,
    webgraph_arc_bits: int = 4,
    vertex_index_row_bytes: int = 16,
    shard_count: int = 1024,
) -> dict[str, object]:
    """WebGraph-inspired link graph compression capacity plan.

    Estimates `topic_link_edges` storage at 10^9 URL / 10^11 arc scale
    under three representations:

    1. **naive**: current ORM row layout (~64 bytes per arc).
    2. **varint_delta_arc_stream**: delta-coded target ids per source,
       VByte/varint compressed (~6 bytes per arc; matches the existing
       webgraph-inspired-topic-link-arc-stream-v1 stream serialization).
    3. **webgraph_bv_succinct**: Boldi-Vigna WebGraph BV-style succinct
       compression (~4 bits per arc on typical web crawls).

    Plus a vertex index (offset + degree) sized at
    `expected_url_id_count * vertex_index_row_bytes`.

    This is a metadata-only capacity profile. It does not compress any
    arcs at runtime, does not write any offline graph file, does not
    run PageRank or connected components, and does not change frontier
    behaviour.
    """
    if isinstance(expected_url_id_count, bool) or expected_url_id_count < 1:
        raise ValueError("expected_url_id_count must be >= 1")
    if isinstance(expected_arc_count, bool) or expected_arc_count < 1:
        raise ValueError("expected_arc_count must be >= 1")
    if isinstance(naive_row_bytes, bool) or naive_row_bytes < 1:
        raise ValueError("naive_row_bytes must be >= 1")
    if isinstance(varint_arc_bytes, bool) or varint_arc_bytes < 1:
        raise ValueError("varint_arc_bytes must be >= 1")
    if isinstance(webgraph_arc_bits, bool) or webgraph_arc_bits < 1:
        raise ValueError("webgraph_arc_bits must be >= 1")
    if isinstance(vertex_index_row_bytes, bool) or vertex_index_row_bytes < 1:
        raise ValueError("vertex_index_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if expected_arc_count < expected_url_id_count:
        raise ValueError("expected_arc_count must be >= expected_url_id_count")

    naive_total_bytes = expected_arc_count * naive_row_bytes
    varint_total_bytes = expected_arc_count * varint_arc_bytes
    webgraph_total_bits = expected_arc_count * webgraph_arc_bits
    webgraph_total_bytes = math.ceil(webgraph_total_bits / 8)
    vertex_index_total_bytes = expected_url_id_count * vertex_index_row_bytes

    varint_savings_rate = round(1 - varint_total_bytes / naive_total_bytes, 3)
    webgraph_savings_rate = round(1 - webgraph_total_bytes / naive_total_bytes, 3)

    naive_bytes_per_shard = math.ceil(naive_total_bytes / shard_count)
    varint_bytes_per_shard = math.ceil(varint_total_bytes / shard_count)
    webgraph_bytes_per_shard = math.ceil(webgraph_total_bytes / shard_count)
    vertex_index_bytes_per_shard = math.ceil(vertex_index_total_bytes / shard_count)

    average_out_degree = round(expected_arc_count / expected_url_id_count, 3)

    return {
        "profile": TOPIC_LINK_GRAPH_COMPRESSION_CAPACITY_PLAN_PROFILE,
        "source": "graph.topic_link_edges.topic_link_graph_compression_capacity_plan",
        "compression_model": "naive_row_versus_varint_delta_arc_stream_versus_webgraph_bv",
        "expected_url_id_count": expected_url_id_count,
        "expected_arc_count": expected_arc_count,
        "average_out_degree": average_out_degree,
        "naive_representation": {
            "row_layout": "topic_link_edge_orm_row",
            "row_bytes": naive_row_bytes,
            "total_bytes": naive_total_bytes,
            "total_pebibytes": round(naive_total_bytes / (1024**5), 3),
            "row_shape": [
                "source_url_id",
                "target_url_id",
                "observation_count",
                "first_observed_at",
                "last_observed_at",
                "last_topic_score",
                "max_topic_score",
                "last_scorer_version_prefix",
            ],
            "raw_url_persisted": False,
        },
        "varint_delta_arc_stream": {
            "format": "delta_coded_target_ids_per_source_with_vbyte_varint",
            "stream_profile": TOPIC_LINK_ARC_STREAM_PROFILE,
            "bytes_per_arc": varint_arc_bytes,
            "total_bytes": varint_total_bytes,
            "total_pebibytes": round(varint_total_bytes / (1024**5), 3),
            "estimated_savings_rate_vs_naive": varint_savings_rate,
            "estimated_savings_bytes_vs_naive": naive_total_bytes - varint_total_bytes,
            "estimated_savings_pebibytes_vs_naive": round(
                (naive_total_bytes - varint_total_bytes) / (1024**5), 3
            ),
        },
        "webgraph_bv_succinct": {
            "format": "boldi_vigna_webgraph_bv_succinct",
            "reference": "webgraph_external_research_note",
            "bits_per_arc": webgraph_arc_bits,
            "total_bits": webgraph_total_bits,
            "total_bytes": webgraph_total_bytes,
            "total_pebibytes": round(webgraph_total_bytes / (1024**5), 3),
            "estimated_savings_rate_vs_naive": webgraph_savings_rate,
            "estimated_savings_bytes_vs_naive": naive_total_bytes - webgraph_total_bytes,
            "estimated_savings_pebibytes_vs_naive": round(
                (naive_total_bytes - webgraph_total_bytes) / (1024**5), 3
            ),
        },
        "vertex_index": {
            "row_shape": ["url_id", "arc_offset", "out_degree"],
            "row_bytes": vertex_index_row_bytes,
            "row_count": expected_url_id_count,
            "total_bytes": vertex_index_total_bytes,
            "total_tebibytes": round(vertex_index_total_bytes / (1024**4), 3),
            "raw_url_persisted": False,
        },
        "compression_layer_contract": {
            "naive_for": "current_orm_row_in_postgres_with_runtime_topic_score_lookups",
            "varint_delta_for": "offline_arc_stream_export_and_keyset_paged_arc_replay",
            "webgraph_bv_for": "very_long_term_cold_compressed_arc_archive_only_offline_graph_analytics",
            "vertex_index_for": "random_access_lookup_by_source_url_id_into_arc_stream_or_bv_file",
            "live_frontier_runtime_uses": "naive_orm_rows_or_precomputed_compact_features",
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "source_url_id_hash_prefix",
            "naive_bytes_per_shard": naive_bytes_per_shard,
            "varint_bytes_per_shard": varint_bytes_per_shard,
            "webgraph_bytes_per_shard": webgraph_bytes_per_shard,
            "webgraph_gibibytes_per_shard": round(webgraph_bytes_per_shard / (1024**3), 3),
            "vertex_index_bytes_per_shard": vertex_index_bytes_per_shard,
        },
        "complement_with": {
            "topic_link_arc_stream": "keyset_paged_compact_arc_stream_for_offline_export",
            "topic_graph_feature_snapshot": "bounded_url_level_graph_feature_preview",
            "topic_graph_host_domain_feature_profile": "host_and_domain_aggregate_graph_features",
            "common_crawl_webgraphs": "host_and_domain_aggregate_web_graph_snapshot_export",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_compressor",
            "not_webgraph_runtime",
            "not_bv_encoder",
            "not_pagerank",
            "not_connected_components",
            "not_live_frontier_ranking",
            "not_arc_stream_writer",
            "not_vertex_index_writer",
            "raw_urls_not_returned",
            "raw_arcs_not_returned",
        ],
    }


def _serialize_topic_link_arc(row: TopicLinkEdge) -> dict[str, object]:
    arc: dict[str, object] = {
        "source_url_id": row.source_url_id,
        "target_url_id": row.target_url_id,
        "observation_count": row.observation_count,
    }
    if row.last_topic_score is not None:
        arc["last_topic_score"] = row.last_topic_score
    if row.max_topic_score is not None:
        arc["max_topic_score"] = row.max_topic_score
    if row.last_scorer_version:
        arc["last_scorer_version"] = row.last_scorer_version
    if row.last_observed_at is not None:
        arc["last_observed_at"] = row.last_observed_at.isoformat()
    return arc
