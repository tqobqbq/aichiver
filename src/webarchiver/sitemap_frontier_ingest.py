from __future__ import annotations

from datetime import UTC, datetime
from typing import Callable

from webarchiver.db.models import FrontierLearningEvent, TopicFrontierState
from webarchiver.scheduler.sitemaps import ParsedSitemap, SitemapUrlEntry
from webarchiver.scheduler.url_identity import compact_frontier_duplicate_key
from webarchiver.shared_storage import ingest_discovered_url

IngestUrlFn = Callable[..., object]


def ingest_sitemap_frontier_entries(
    db,
    *,
    sitemap_url: str,
    parsed: ParsedSitemap,
    discovered_at: datetime | None = None,
    crawl_job_id: int | None = None,
    limit: int = 500,
    ingest_url_fn: IngestUrlFn | None = None,
) -> dict[str, object]:
    now = discovered_at or datetime.now(UTC)
    source_url_row = _ingest_url(db, sitemap_url, ingest_url_fn=ingest_url_fn)
    source_url_id = getattr(source_url_row, "id", None)
    ingested_count = 0
    event_count = 0
    seen_duplicate_keys: set[str] = set()
    for entry in parsed.urls:
        if ingested_count >= limit:
            break
        duplicate_cluster_key = _compact_duplicate_key(entry.url)
        if duplicate_cluster_key is not None:
            if duplicate_cluster_key in seen_duplicate_keys:
                continue
            seen_duplicate_keys.add(duplicate_cluster_key)
        url_row = _ingest_url(db, entry.url, ingest_url_fn=ingest_url_fn)
        url_id = getattr(url_row, "id", None)
        if url_id is None:
            continue
        evidence = _sitemap_entry_evidence(sitemap_url=sitemap_url, parsed=parsed, entry=entry)
        state = _ensure_sitemap_frontier_state(
            db,
            url_id=url_id,
            discovered_at=now,
            discovery_source_url_id=source_url_id,
            priority_score=entry.priority_hint or 0,
            duplicate_cluster_key=duplicate_cluster_key,
            evidence=evidence,
        )
        db.flush()
        db.add(
            FrontierLearningEvent(
                event_type="sitemap_url_discovered",
                source="sitemap",
                reviewed=False,
                url_id=url_id,
                topic_frontier_state_id=getattr(state, "id", None),
                crawl_job_id=crawl_job_id,
                effective_at=now,
                after_json=_frontier_state_snapshot(state),
                evidence_json={
                    **evidence,
                    "parser_warnings": list(parsed.warnings),
                },
            )
        )
        ingested_count += 1
        event_count += 1
    return {
        "sitemap_url": sitemap_url,
        "kind": parsed.kind,
        "ingested_url_count": ingested_count,
        "event_count": event_count,
        "warning_count": len(parsed.warnings),
    }


def ingest_sitemap_frontier_refs(
    db,
    *,
    source_url: str,
    parsed: ParsedSitemap,
    discovered_at: datetime | None = None,
    crawl_job_id: int | None = None,
    limit: int = 500,
    ingest_url_fn: IngestUrlFn | None = None,
) -> dict[str, object]:
    now = discovered_at or datetime.now(UTC)
    _ingest_url(db, source_url, ingest_url_fn=ingest_url_fn)
    event_count = 0
    ingested_count = 0
    for entry in parsed.sitemap_urls[:limit]:
        url_row = _ingest_url(db, entry.url, ingest_url_fn=ingest_url_fn)
        url_id = getattr(url_row, "id", None)
        if url_id is None:
            continue
        evidence = _sitemap_ref_evidence(source_url=source_url, parsed=parsed, entry=entry)
        db.add(
            FrontierLearningEvent(
                event_type="sitemap_ref_discovered",
                source=_sitemap_ref_event_source(parsed),
                reviewed=False,
                url_id=url_id,
                topic_frontier_state_id=None,
                crawl_job_id=crawl_job_id,
                effective_at=now,
                after_json={
                    "url_id": url_id,
                    "metadata": evidence,
                },
                evidence_json={
                    **evidence,
                    "parser_warnings": list(parsed.warnings),
                },
            )
        )
        ingested_count += 1
        event_count += 1
    return {
        "source_url": source_url,
        "kind": parsed.kind,
        "ingested_sitemap_ref_count": ingested_count,
        "event_count": event_count,
        "warning_count": len(parsed.warnings),
    }


def _ingest_url(db, url: str, *, ingest_url_fn: IngestUrlFn | None) -> object:
    if ingest_url_fn is not None:
        return ingest_url_fn(url, method_name="get")
    return ingest_discovered_url(db, url, method_name="get")


def _ensure_sitemap_frontier_state(
    db,
    *,
    url_id: int,
    discovered_at: datetime,
    discovery_source_url_id: int | None,
    priority_score: int,
    duplicate_cluster_key: str | None,
    evidence: dict[str, object],
) -> TopicFrontierState:
    state = db.query(TopicFrontierState).filter(TopicFrontierState.url_id == url_id).one_or_none()
    if state is None:
        state = TopicFrontierState(
            url_id=url_id,
            discovered_at=discovered_at,
            discovery_depth=0,
            discovery_source_url_id=discovery_source_url_id,
            discovery_source_capture_kind="sitemap",
            discovery_source_capture_id=None,
            crawl_status="queued",
            priority_score=priority_score,
            topic_score=0,
            uncertainty_score=100,
            duplicate_cluster_key=duplicate_cluster_key,
            metadata_json={"sitemap_discovery": evidence},
        )
        db.add(state)
        return state
    if state.discovered_at is None or discovered_at < state.discovered_at:
        state.discovered_at = discovered_at
    if state.discovery_depth > 0:
        state.discovery_depth = 0
        state.discovery_source_url_id = discovery_source_url_id
        state.discovery_source_capture_kind = "sitemap"
        state.discovery_source_capture_id = None
    if priority_score > (state.priority_score or 0):
        state.priority_score = priority_score
    if duplicate_cluster_key is not None and state.duplicate_cluster_key != duplicate_cluster_key:
        state.duplicate_cluster_key = duplicate_cluster_key
    metadata = dict(state.metadata_json or {})
    metadata["sitemap_discovery"] = evidence
    state.metadata_json = metadata
    return state


def _compact_duplicate_key(url: str) -> str | None:
    try:
        return compact_frontier_duplicate_key(url)
    except ValueError:
        return None


def _sitemap_entry_evidence(*, sitemap_url: str, parsed: ParsedSitemap, entry: SitemapUrlEntry) -> dict[str, object]:
    return {
        "source": "scheduler.sitemaps",
        "sitemap_url": sitemap_url,
        "parser_kind": parsed.kind,
        "url": entry.url,
        "lastmod": _datetime_json(entry.lastmod),
        "changefreq": entry.changefreq,
        "revisit_hint": entry.revisit_hint,
        "priority": entry.priority,
        "priority_hint": entry.priority_hint,
    }


def _sitemap_ref_evidence(*, source_url: str, parsed: ParsedSitemap, entry: SitemapUrlEntry) -> dict[str, object]:
    return {
        "source": "scheduler.sitemaps",
        "source_url": source_url,
        "parser_kind": parsed.kind,
        "sitemap_url": entry.url,
        "lastmod": _datetime_json(entry.lastmod),
    }


def _sitemap_ref_event_source(parsed: ParsedSitemap) -> str:
    if parsed.kind == "robots":
        return "robots"
    return "sitemap"


def _frontier_state_snapshot(state: TopicFrontierState) -> dict[str, object]:
    return {
        "url_id": state.url_id,
        "crawl_status": state.crawl_status,
        "discovery_depth": state.discovery_depth,
        "priority_score": state.priority_score,
        "topic_score": state.topic_score,
        "uncertainty_score": state.uncertainty_score,
        "next_eligible_at": state.next_eligible_at.isoformat() if state.next_eligible_at else None,
        "duplicate_cluster_key": state.duplicate_cluster_key,
        "metadata": state.metadata_json or {},
    }


def _datetime_json(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None
