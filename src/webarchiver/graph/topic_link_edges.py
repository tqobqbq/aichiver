from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from webarchiver.db.models import TopicLinkEdge

TOPIC_LINK_ARC_STREAM_PROFILE = "webgraph-inspired-topic-link-arc-stream-v1"
TOPIC_GRAPH_FEATURE_SNAPSHOT_PROFILE = "graphx-inspired-topic-link-graph-feature-snapshot-v1"
TOPIC_GRAPH_HOST_DOMAIN_FEATURE_PROFILE = "commoncrawl-inspired-topic-link-host-domain-feature-profile-v1"
TOPIC_LINK_GRAPH_COMPRESSION_CAPACITY_PLAN_PROFILE = (
    "webgraph-inspired-topic-link-graph-compression-capacity-plan-v1"
)
DEFAULT_TOPIC_LINK_ARC_STREAM_LIMIT = 1000
MAX_TOPIC_LINK_ARC_STREAM_LIMIT = 10000
TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT = 10


def record_topic_link_edge(
    db: Session,
    *,
    source_url_id: int | None = None,
    target_url_id: int | None = None,
    score_json: dict | None = None,
) -> TopicLinkEdge | None:
    if source_url_id is None or target_url_id is None:
        return None
    now = datetime.now(UTC)
    edge = (
        db.query(TopicLinkEdge)
        .filter(
            TopicLinkEdge.source_url_id == source_url_id,
            TopicLinkEdge.target_url_id == target_url_id,
        )
        .one_or_none()
    )
    topic_score = _score_value(score_json, "hit_score")
    scorer_version = _string_value(score_json, "scorer_version")
    if edge is None:
        edge = TopicLinkEdge(
            source_url_id=source_url_id,
            target_url_id=target_url_id,
            observation_count=1,
            first_observed_at=now,
            last_observed_at=now,
            last_topic_score=topic_score,
            max_topic_score=topic_score,
            last_scorer_version=scorer_version,
        )
        db.add(edge)
    else:
        edge.observation_count = (edge.observation_count or 0) + 1
        if edge.first_observed_at is None:
            edge.first_observed_at = now
        edge.last_observed_at = now
        edge.last_topic_score = topic_score
        if topic_score is not None:
            edge.max_topic_score = topic_score if edge.max_topic_score is None else max(edge.max_topic_score, topic_score)
        edge.last_scorer_version = scorer_version
    db.flush()
    return edge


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


def _top_graph_feature_rows(rows: object, *, degree_key: str) -> list[dict[str, int]]:
    return sorted(
        [dict(row) for row in rows],
        key=lambda row: (
            -int(row.get(degree_key, 0)),
            -int(row.get("observation_count", 0)),
            int(row.get("target_url_id", row.get("source_url_id", 0))),
        ),
    )[:TOPIC_GRAPH_FEATURE_PREVIEW_LIMIT]


def _score_value(score_json: dict | None, key: str) -> int | None:
    if not isinstance(score_json, dict):
        return None
    value = score_json.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _string_value(score_json: dict | None, key: str) -> str | None:
    if not isinstance(score_json, dict):
        return None
    value = score_json.get(key)
    return value if isinstance(value, str) and value else None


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
