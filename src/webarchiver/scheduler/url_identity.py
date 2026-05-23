from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import math
import os
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

try:  # pragma: no cover - import guard exercised via integration
    import tldextract as _tldextract
except ImportError:  # pragma: no cover - allow project to import without dep
    _tldextract = None  # type: ignore[assignment]


_PSL_EXTRACTOR = None
_SURT_TRACKING_QUERY_KEYS = {
    "__cf_bm",
    "dclid",
    "fbclid",
    "gclid",
    "jsessionid",
    "mc_cid",
    "mc_eid",
    "msclkid",
    "phpsessid",
    "sessionid",
    "s_session_id",
}


def _truthy_env(name: str) -> bool:
    return os.getenv(name, "").lower() in {"1", "true", "yes"}


def _configured_psl_snapshot_path() -> str:
    return os.getenv("WEBARCHIVER_PUBLIC_SUFFIX_LIST_PATH", "").strip()


def _psl_snapshot_file_url(snapshot_path: str) -> str:
    return Path(snapshot_path).expanduser().resolve().as_uri()


def _psl_snapshot_digest_prefix(snapshot_path: str) -> str | None:
    if not snapshot_path:
        return None
    try:
        return hashlib.sha256(Path(snapshot_path).expanduser().read_bytes()).hexdigest()[:16]
    except OSError:
        return None


def _psl_snapshot_available(snapshot_path: str) -> bool:
    return bool(snapshot_path) and Path(snapshot_path).expanduser().is_file()


def _public_suffix_extractor():
    """Return a process-wide ``tldextract.TLDExtract`` configured for archive use.

    The extractor includes Mozilla PSL *private* domains so that GitHub Pages
    projects, S3 buckets, Vercel apps, and similar shared-suffix hosts are
    treated as distinct registered domains for host-budget purposes. When
    ``WEBARCHIVER_PUBLIC_SUFFIX_LIST_PATH`` points at a local snapshot, that
    file is used as the only suffix source. When ``WEBARCHIVER_TLDEXTRACT_OFFLINE``
    is truthy or ``tldextract`` is not importable, runtime network refreshes are
    suppressed so that frontier scheduling stays deterministic and never blocks
    on PSL fetch.
    """

    global _PSL_EXTRACTOR
    if _PSL_EXTRACTOR is not None:
        return _PSL_EXTRACTOR
    if _tldextract is None:
        return None
    offline = _truthy_env("WEBARCHIVER_TLDEXTRACT_OFFLINE")
    snapshot_path = _configured_psl_snapshot_path()
    snapshot_available = _psl_snapshot_available(snapshot_path)
    suffix_urls: tuple[str, ...] = ()
    if snapshot_available:
        suffix_urls = (_psl_snapshot_file_url(snapshot_path),)
    elif snapshot_path:
        suffix_urls = ()
    elif not offline:
        suffix_urls = ("https://publicsuffix.org/list/public_suffix_list.dat",)
    _PSL_EXTRACTOR = _tldextract.TLDExtract(
        include_psl_private_domains=True,
        suffix_list_urls=suffix_urls,
        fallback_to_snapshot=not snapshot_available,
    )
    return _PSL_EXTRACTOR


def _normalize_url_for_extract(url: str) -> str:
    candidate = (url or "").strip()
    if not candidate:
        return ""
    if "://" in candidate:
        return candidate
    return "//" + candidate


def registered_domain(url: str) -> str:
    """Return the public-suffix-aware registered domain for ``url``.

    Falls back to an empty string when the URL has no hostname or the
    hostname is an IP address / non-PSL identifier such as ``localhost``.
    """

    candidate = _normalize_url_for_extract(url)
    if not candidate:
        return ""
    extractor = _public_suffix_extractor()
    if extractor is None:
        # Library missing: degrade gracefully to the bare hostname.
        host = urlsplit(candidate).hostname or ""
        return host.lower()
    result = extractor(candidate)
    apex = (result.top_domain_under_public_suffix or "").lower()
    return apex


def apex_components(url: str) -> tuple[str, str | None]:
    """Return ``(apex_domain, subdomain_or_none)`` using the PSL.

    The apex is the eTLD+1 (or eTLD+private suffix when applicable). The
    subdomain is everything to the left of the apex; ``None`` when the URL
    is hosted directly on the apex.
    """

    candidate = _normalize_url_for_extract(url)
    if not candidate:
        return "", None
    extractor = _public_suffix_extractor()
    if extractor is None:
        host = (urlsplit(candidate).hostname or "").lower()
        if not host:
            return "", None
        return host, None
    result = extractor(candidate)
    apex = (result.top_domain_under_public_suffix or "").lower()
    subdomain = (result.subdomain or "").lower() or None
    return apex, subdomain


def public_suffix_identity_profile(sample_urls: list[str] | None = None) -> dict[str, object]:
    """Return compact evidence for the public-suffix domain identity layer."""

    urls = sample_urls or [
        "https://forum.example.co.uk/thread/1",
        "https://blog.bar.github.io/post",
        "https://192.168.1.1/",
    ]
    extractor = _public_suffix_extractor()
    extractor_available = extractor is not None
    offline = _truthy_env("WEBARCHIVER_TLDEXTRACT_OFFLINE")
    snapshot_path = _configured_psl_snapshot_path()
    snapshot_digest_prefix = _psl_snapshot_digest_prefix(snapshot_path)
    snapshot_configured = bool(snapshot_path)
    snapshot_available = _psl_snapshot_available(snapshot_path)
    sample_limit = min(len(urls), 10)
    sample_profiles: list[dict[str, object]] = []
    for url in urls[:sample_limit]:
        candidate = _normalize_url_for_extract(url)
        host = (urlsplit(candidate).hostname or "").lower() if candidate else ""
        apex = registered_domain(url)
        fallback_apex = host if host and not apex else apex
        component_apex, subdomain = apex_components(url)
        sample_profiles.append(
            {
                "input_url_present": bool(str(url or "").strip()),
                "host": host,
                "registered_domain": apex,
                "apex_domain_for_storage": component_apex or fallback_apex,
                "subdomain": subdomain,
                "fallback_to_bare_hostname": bool(host and not apex),
            }
        )

    limitations = [
        "read_only_identity_profile",
        "not_psl_update_checker",
        "not_domain_backfill_migration",
        "not_runtime_budget_mutation",
        "raw_urls_not_returned",
    ]
    if not snapshot_configured:
        limitations.insert(1, "not_psl_snapshot_pin")

    return {
        "profile": "tldextract-inspired-public-suffix-identity-profile-v1",
        "source": "scheduler.url_identity.public_suffix_identity_profile",
        "extractor": "tldextract" if extractor_available else "bare-hostname-fallback",
        "extractor_available": extractor_available,
        "include_psl_private_domains": extractor_available,
        "suffix_list_source": "configured_local_snapshot" if snapshot_available else "configured_local_snapshot_unavailable_fallback" if snapshot_configured else "runtime_publicsuffix_org_refresh_allowed" if extractor_available and not offline else "offline_or_packaged_snapshot_only",
        "offline_mode": offline or snapshot_configured or not extractor_available,
        "configured_snapshot_path_present": snapshot_configured,
        "configured_snapshot_digest_prefix": snapshot_digest_prefix,
        "configured_snapshot_available": snapshot_available,
        "apex_storage_contract": "apex_domains.apex_hostname=eTLD_plus_one_or_private_suffix_owner",
        "full_domain_storage_contract": "full_domains.subdomain=labels_above_apex_or_null",
        "host_budget_contract": "host_budget_and_frontier_grouping_use_apex_domain",
        "sample_limit": sample_limit,
        "sample_profiles": sample_profiles,
        "limitations": limitations,
    }


def canonical_frontier_key(url: str) -> str:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    hostname = (parts.hostname or "").lower()
    port = parts.port
    netloc = hostname
    if port is not None and not _is_default_port(scheme, port):
        netloc = f"{netloc}:{port}"
    path = parts.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    query_items = [
        (key.lower(), value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid", "dclid"}
    ]
    query = urlencode(sorted(query_items))
    return urlunsplit((scheme, netloc, path, query, ""))


def surt_canonical_key(url: str) -> str:
    """Return a SURT-style archive lookup key without changing frontier identity.

    This is intentionally separate from ``canonical_frontier_key()``. Frontier
    duplicate identity has persisted hashes; replay/CDX lookup needs a
    sort-friendly, archive-compatible key.
    """

    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host_key = _surt_host_key(parts.hostname or "")
    port = parts.port
    if port is not None and not _is_default_port(scheme, port):
        host_key = f"{host_key}:{port}" if host_key else f":{port}"
    path = parts.path or "/"
    query_items = [
        (key.lower(), value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not _is_surt_tracking_query_key(key)
    ]
    query = urlencode(sorted(query_items))
    suffix = f"{path}?{query}" if query else path
    return f"{host_key}){suffix}" if host_key else suffix


def canonical_frontier_hash(canonical_key: str) -> str:
    return hashlib.sha256(canonical_key.encode("utf-8")).hexdigest()


def compact_frontier_duplicate_key(url: str) -> str:
    return canonical_frontier_hash(canonical_frontier_key(url))


def frontier_url_seen_filter_key(url: str, *, shard_count: int = 1024) -> dict[str, object]:
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    canonical_key = canonical_frontier_key(url)
    canonical_hash = canonical_frontier_hash(canonical_key)
    canonical_hash_prefix = canonical_hash[:16]
    shard_id = int(canonical_hash_prefix, 16) % shard_count
    return {
        "profile": "redisbloom-rocksdb-inspired-url-seen-filter-key-v1",
        "source": "scheduler.url_identity.frontier_url_seen_filter_key",
        "canonicalization_source": "scheduler.url_identity.canonical_frontier_key",
        "membership_model": "probabilistic_approximate_membership",
        "hash_algorithm": "sha256",
        "canonical_hash_prefix": canonical_hash_prefix,
        "shard_count": shard_count,
        "shard_id": shard_id,
        "filter_key": f"frontier-seen:shard={shard_id:04d}:digest={canonical_hash_prefix}",
        "raw_url_persisted": False,
        "limitations": [
            "diagnostic_key_only",
            "not_url_seen_store",
            "not_runtime_membership_check",
            "false_positive_possible",
            "not_content_seen_fingerprint",
        ],
    }


def mercator_host_locality_key(url: str, *, prefix_bits: int = 64) -> dict[str, object]:
    if prefix_bits < 4 or prefix_bits > 128 or prefix_bits % 4 != 0:
        raise ValueError("prefix_bits must be a multiple of 4 between 4 and 128")

    canonical_key = canonical_frontier_key(url)
    parts = urlsplit(canonical_key)
    host = parts.hostname or ""
    prefix_chars = prefix_bits // 4
    host_hash_prefix = hashlib.sha256(host.encode("utf-8")).hexdigest()[:prefix_chars]
    canonical_hash = canonical_frontier_hash(canonical_key)
    locality_key = f"{host_hash_prefix}{canonical_hash[prefix_chars:]}"
    return {
        "profile": "mercator-inspired-host-locality-url-key-v1",
        "source": "scheduler.url_identity.mercator_host_locality_key",
        "canonicalization_source": "scheduler.url_identity.canonical_frontier_key",
        "host_hash_prefix_bits": prefix_bits,
        "host_hash_prefix": host_hash_prefix,
        "locality_key": locality_key,
        "hash_algorithm": "sha256",
        "limitations": [
            "not_url_seen_store",
            "not_content_seen_fingerprint",
            "diagnostic_identity_only",
        ],
    }


def frontier_host_partition(url: str, *, partition_count: int = 1024) -> dict[str, object]:
    if partition_count < 1:
        raise ValueError("partition_count must be >= 1")
    parts = urlsplit(canonical_frontier_key(url))
    partition_key = parts.hostname or ""
    digest = hashlib.sha256(partition_key.encode("utf-8")).hexdigest()
    hash_prefix = digest[:16]
    return {
        "profile": "ubicrawler-inspired-frontier-host-partition-v1",
        "source": "scheduler.url_identity.frontier_host_partition",
        "partition_key_kind": "host",
        "partition_count": partition_count,
        "partition_id": int(hash_prefix, 16) % partition_count,
        "partition_key_hash_prefix": hash_prefix,
        "hash_algorithm": "sha256",
        "limitations": [
            "modulo_partition_not_consistent_hash_ring",
            "diagnostic_assignment_only",
            "not_worker_lease",
        ],
    }


def frontier_worker_assignment(
    url: str,
    *,
    worker_ids: list[str],
    ring_version: str = "default",
    replica_count: int = 1,
) -> dict[str, object]:
    workers = _normalize_worker_ids(worker_ids)
    _validate_replica_count(replica_count)
    normalized_ring_version = ring_version.strip() or "default"
    parts = urlsplit(canonical_frontier_key(url))
    partition_key = parts.hostname or ""
    partition_hash_prefix = hashlib.sha256(partition_key.encode("utf-8")).hexdigest()[:16]
    assigned_worker, best_score = _highest_random_weight_worker(
        partition_key,
        workers=workers,
        ring_version=normalized_ring_version,
        replica_count=replica_count,
    )

    return {
        "profile": "ubicrawler-inspired-frontier-worker-assignment-v1",
        "source": "scheduler.url_identity.frontier_worker_assignment",
        "partition_key_kind": "host",
        "partition_key_hash_prefix": partition_hash_prefix,
        "assignment_algorithm": "highest-random-weight",
        "hash_algorithm": "sha256",
        "ring_version": normalized_ring_version,
        "replica_count": replica_count,
        "worker_count": len(workers),
        "worker_set_hash": _worker_set_hash(
            workers=workers,
            ring_version=normalized_ring_version,
            replica_count=replica_count,
        ),
        "assigned_worker_id": assigned_worker,
        "assignment_score_hash_prefix": best_score[:16],
        "limitations": [
            "diagnostic_assignment_only",
            "not_frontier_claim",
            "not_worker_lease",
            "no_failure_detector",
        ],
    }


def frontier_worker_rebalance_plan(
    urls: list[str],
    *,
    current_worker_ids: list[str],
    next_worker_ids: list[str],
    current_ring_version: str = "current",
    next_ring_version: str = "next",
    replica_count: int = 1,
    moved_host_sample_limit: int = 10,
) -> dict[str, object]:
    current_workers = _normalize_worker_ids(current_worker_ids)
    next_workers = _normalize_worker_ids(next_worker_ids)
    _validate_replica_count(replica_count)
    if isinstance(moved_host_sample_limit, bool) or moved_host_sample_limit < 0:
        raise ValueError("moved_host_sample_limit must be >= 0")

    current_version = current_ring_version.strip() or "current"
    next_version = next_ring_version.strip() or "next"
    host_url_counts: dict[str, int] = {}
    for url in urls:
        parts = urlsplit(canonical_frontier_key(str(url)))
        host = parts.hostname or ""
        host_url_counts[host] = host_url_counts.get(host, 0) + 1

    worker_ids = sorted(set(current_workers) | set(next_workers))
    worker_delta = {
        worker_id: {
            "current_host_count": 0,
            "next_host_count": 0,
            "current_url_count": 0,
            "next_url_count": 0,
            "gained_host_count": 0,
            "lost_host_count": 0,
        }
        for worker_id in worker_ids
    }
    moved_host_samples: list[dict[str, object]] = []
    moved_host_count = 0
    moved_url_count = 0
    retained_host_count = 0
    retained_url_count = 0

    for host, url_count in sorted(host_url_counts.items()):
        current_worker, _ = _highest_random_weight_worker(
            host,
            workers=current_workers,
            ring_version=current_version,
            replica_count=replica_count,
        )
        next_worker, _ = _highest_random_weight_worker(
            host,
            workers=next_workers,
            ring_version=next_version,
            replica_count=replica_count,
        )
        worker_delta[current_worker]["current_host_count"] += 1
        worker_delta[current_worker]["current_url_count"] += url_count
        worker_delta[next_worker]["next_host_count"] += 1
        worker_delta[next_worker]["next_url_count"] += url_count
        host_hash_prefix = hashlib.sha256(host.encode("utf-8")).hexdigest()[:16]
        if current_worker == next_worker:
            retained_host_count += 1
            retained_url_count += url_count
            continue

        moved_host_count += 1
        moved_url_count += url_count
        worker_delta[next_worker]["gained_host_count"] += 1
        worker_delta[current_worker]["lost_host_count"] += 1
        if len(moved_host_samples) < moved_host_sample_limit:
            moved_host_samples.append(
                {
                    "host_hash_prefix": host_hash_prefix,
                    "current_worker_id": current_worker,
                    "next_worker_id": next_worker,
                    "url_count": url_count,
                }
            )

    observed_host_count = len(host_url_counts)
    sampled_url_count = len(urls)
    added_workers = sorted(set(next_workers) - set(current_workers))
    removed_workers = sorted(set(current_workers) - set(next_workers))
    retained_workers = sorted(set(current_workers) & set(next_workers))

    return {
        "profile": "rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1",
        "source": "scheduler.url_identity.frontier_worker_rebalance_plan",
        "assignment_algorithm": "highest-random-weight",
        "partition_key_kind": "host",
        "hash_algorithm": "sha256",
        "replica_count": replica_count,
        "sampled_url_count": sampled_url_count,
        "observed_host_count": observed_host_count,
        "current_ring": {
            "ring_version": current_version,
            "worker_count": len(current_workers),
            "worker_set_hash": _worker_set_hash(
                workers=current_workers,
                ring_version=current_version,
                replica_count=replica_count,
            ),
        },
        "next_ring": {
            "ring_version": next_version,
            "worker_count": len(next_workers),
            "worker_set_hash": _worker_set_hash(
                workers=next_workers,
                ring_version=next_version,
                replica_count=replica_count,
            ),
        },
        "worker_membership_delta": {
            "added_worker_count": len(added_workers),
            "removed_worker_count": len(removed_workers),
            "retained_worker_count": len(retained_workers),
            "added_worker_ids": added_workers,
            "removed_worker_ids": removed_workers,
        },
        "moved_host_count": moved_host_count,
        "retained_host_count": retained_host_count,
        "moved_url_count": moved_url_count,
        "retained_url_count": retained_url_count,
        "host_movement_rate": round(moved_host_count / observed_host_count, 3) if observed_host_count else 0.0,
        "url_movement_rate": round(moved_url_count / sampled_url_count, 3) if sampled_url_count else 0.0,
        "per_worker_delta": worker_delta,
        "moved_host_samples": moved_host_samples,
        "moved_host_sample_limit": moved_host_sample_limit,
        "moved_host_sample_count": len(moved_host_samples),
        "moved_host_samples_truncated": moved_host_count > moved_host_sample_limit,
        "raw_urls_persisted": False,
        "limitations": [
            "sample_only",
            "not_frontier_claim",
            "not_worker_lease",
            "no_failure_detector",
            "raw_urls_not_returned",
        ],
    }


def frontier_worker_lease_plan(
    *,
    worker_count: int,
    shard_count: int = 1024,
    host_partition_count: int = 8192,
    lease_duration_seconds: int = 30,
    heartbeat_interval_seconds: int = 10,
) -> dict[str, object]:
    if isinstance(worker_count, bool) or worker_count < 1:
        raise ValueError("worker_count must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(host_partition_count, bool) or host_partition_count < 1:
        raise ValueError("host_partition_count must be >= 1")
    if isinstance(lease_duration_seconds, bool) or lease_duration_seconds < 1:
        raise ValueError("lease_duration_seconds must be >= 1")
    if isinstance(heartbeat_interval_seconds, bool) or heartbeat_interval_seconds < 1:
        raise ValueError("heartbeat_interval_seconds must be >= 1")
    if heartbeat_interval_seconds > lease_duration_seconds:
        raise ValueError("heartbeat_interval_seconds must be <= lease_duration_seconds")

    worker_lease_count = shard_count
    estimated_heartbeat_writes_per_second = math.ceil(worker_lease_count / heartbeat_interval_seconds)
    shards_per_worker = math.ceil(shard_count / worker_count)
    host_partitions_per_worker = math.ceil(host_partition_count / worker_count)

    return {
        "profile": "kubernetes-inspired-frontier-worker-lease-plan-v1",
        "source": "scheduler.url_identity.frontier_worker_lease_plan",
        "coordination_model": "worker_shard_lease_separate_from_per_attempt_lease",
        "worker_count": worker_count,
        "shard_count": shard_count,
        "host_partition_count": host_partition_count,
        "worker_lease_count": worker_lease_count,
        "lease_scope": "shard",
        "lease_duration_seconds": lease_duration_seconds,
        "heartbeat_interval_seconds": heartbeat_interval_seconds,
        "estimated_heartbeat_writes_per_second": estimated_heartbeat_writes_per_second,
        "assignment_shape": {
            "worker_assignment_algorithm": "highest-random-weight",
            "shards_per_worker_upper_bound": shards_per_worker,
            "host_partitions_per_worker_upper_bound": host_partitions_per_worker,
            "lease_generation_required": True,
        },
        "lease_record_shape": {
            "key": ["shard_id"],
            "value": [
                "worker_id",
                "lease_generation",
                "acquired_at",
                "renewed_at",
                "expires_at",
                "lease_duration_seconds",
                "transition_count",
                "worker_set_hash",
            ],
        },
        "ready_queue_claim_evidence": {
            "fields": ["worker_id", "worker_lease_generation", "frontier_lease_id", "frontier_attempt_id"],
            "heartbeat_history_persisted_in_hot_row": False,
        },
        "per_attempt_lease_boundary": {
            "table": "frontier_leases",
            "purpose": "url_attempt_visibility_and_result_commit_evidence",
            "not_replaced_by_worker_lease": True,
        },
        "reclaim_model": {
            "expired_worker_generation_action": "scan_owned_ready_rows_then_validate_attempt_lease",
            "late_result_guard": ["frontier_lease_id", "frontier_attempt_id", "lease_token"],
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_worker_loop",
            "not_worker_liveness_probe",
            "not_frontier_claim",
            "not_exactly_once_commit",
        ],
    }


def frontier_service_contract_plan(
    *,
    expected_fetches_per_second: int,
    worker_count: int = 2000,
    get_urls_batch_size: int = 100,
    average_discovered_urls_per_fetch: int = 20,
    average_get_url_entry_bytes: int = 160,
    average_set_url_event_bytes: int = 192,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_fetches_per_second, bool) or expected_fetches_per_second < 1:
        raise ValueError("expected_fetches_per_second must be >= 1")
    if isinstance(worker_count, bool) or worker_count < 1:
        raise ValueError("worker_count must be >= 1")
    if isinstance(get_urls_batch_size, bool) or get_urls_batch_size < 1:
        raise ValueError("get_urls_batch_size must be >= 1")
    if isinstance(average_discovered_urls_per_fetch, bool) or average_discovered_urls_per_fetch < 0:
        raise ValueError("average_discovered_urls_per_fetch must be >= 0")
    if isinstance(average_get_url_entry_bytes, bool) or average_get_url_entry_bytes < 1:
        raise ValueError("average_get_url_entry_bytes must be >= 1")
    if isinstance(average_set_url_event_bytes, bool) or average_set_url_event_bytes < 1:
        raise ValueError("average_set_url_event_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    get_urls_requests_per_second = math.ceil(expected_fetches_per_second / get_urls_batch_size)
    discovery_events_per_second = expected_fetches_per_second * average_discovered_urls_per_fetch
    result_events_per_second = expected_fetches_per_second
    set_urls_events_per_second = result_events_per_second + discovery_events_per_second
    get_urls_response_bytes_per_second = expected_fetches_per_second * average_get_url_entry_bytes
    set_urls_request_bytes_per_second = set_urls_events_per_second * average_set_url_event_bytes
    total_contract_bytes_per_second = get_urls_response_bytes_per_second + set_urls_request_bytes_per_second
    daily_contract_bytes = total_contract_bytes_per_second * 86_400

    return {
        "profile": "urlfrontier-inspired-frontier-service-contract-plan-v1",
        "source": "scheduler.url_identity.frontier_service_contract_plan",
        "contract_model": "frontier_service_pull_geturls_push_seturls",
        "external_reference": "crawler_commons_url_frontier_grpc_geturls_seturls",
        "expected_fetches_per_second": expected_fetches_per_second,
        "worker_count": worker_count,
        "shard_count": shard_count,
        "get_urls_batch_size": get_urls_batch_size,
        "average_discovered_urls_per_fetch": average_discovered_urls_per_fetch,
        "average_get_url_entry_bytes": average_get_url_entry_bytes,
        "average_set_url_event_bytes": average_set_url_event_bytes,
        "estimated_get_urls_requests_per_second": get_urls_requests_per_second,
        "estimated_set_urls_events_per_second": set_urls_events_per_second,
        "estimated_result_events_per_second": result_events_per_second,
        "estimated_discovery_events_per_second": discovery_events_per_second,
        "estimated_get_urls_response_bytes_per_second": get_urls_response_bytes_per_second,
        "estimated_set_urls_request_bytes_per_second": set_urls_request_bytes_per_second,
        "estimated_contract_bytes_per_second": total_contract_bytes_per_second,
        "estimated_contract_tebibytes_per_day": round(daily_contract_bytes / (1024**4), 3),
        "per_worker": {
            "estimated_fetches_per_second": round(expected_fetches_per_second / worker_count, 3),
            "estimated_get_urls_requests_per_second": round(get_urls_requests_per_second / worker_count, 3),
        },
        "per_shard": {
            "estimated_fetches_per_second": math.ceil(expected_fetches_per_second / shard_count),
            "estimated_set_urls_events_per_second": math.ceil(set_urls_events_per_second / shard_count),
        },
        "operation_contracts": {
            "get_urls": {
                "urlfrontier_operation": "GetURLs",
                "webarchiver_current_boundary": [
                    "GET /api/frontier/ready-queue/claim-preview",
                    "POST /api/frontier/ready-queue/claim-next",
                    "POST /api/frontier/worker-tick",
                ],
                "runtime_status": "current_runtime_single_claim_or_single_tick_not_batch_geturls_service",
                "entry_shape": [
                    "queue_or_crawl_job_id",
                    "url_id",
                    "url_digest64",
                    "host_hash64",
                    "ready_at",
                    "priority_bucket",
                    "topic_score_bucket",
                    "worker_id",
                    "worker_lease_generation",
                    "frontier_lease_id",
                ],
            },
            "set_urls": {
                "urlfrontier_operation": "SetURLs",
                "webarchiver_current_boundary": [
                    "frontier_result_commit",
                    "frontier_attempts.result_json",
                    "topic_frontier_states",
                    "discovered_url_upsert_path",
                ],
                "runtime_status": "current_runtime_internal_result_commit_not_external_seturls_ingest",
                "event_shape": [
                    "event_kind",
                    "source_url_id",
                    "target_url_digest64",
                    "attempt_id",
                    "frontier_lease_id",
                    "status",
                    "http_status_bucket",
                    "topic_score_bucket",
                    "discovery_depth",
                    "scorer_version",
                ],
            },
            "queue_management": {
                "urlfrontier_operations": ["ListQueues", "DeleteQueue"],
                "webarchiver_current_boundary": ["GET /api/frontier/jobs", "crawl_jobs.status"],
                "runtime_status": "crawl_job_control_plane_not_urlfrontier_queue_admin",
            },
        },
        "raw_url_policy": {
            "diagnostic_raw_urls_returned": False,
            "future_runtime_geturls_requires_fetch_url_on_authenticated_worker_channel": True,
            "seturls_diagnostic_uses_digest_or_url_id": True,
        },
        "migration_sequence": [
            "keep_frontier_runner_as_authoritative_runtime",
            "define_batch_geturls_response_shape_from_ready_queue_claim_evidence",
            "define_seturls_event_shape_from_result_commit_and_discovery_evidence",
            "add_worker_authenticated_transport_before_returning_fetch_urls",
            "only_then_consider_grpc_or_external_frontier_backend",
        ],
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_grpc_service",
            "not_urlfrontier_implementation",
            "not_batch_geturls_runtime",
            "not_seturls_ingest_runtime",
            "not_frontier_backend_replacement",
            "not_worker_auth_protocol",
            "raw_urls_not_returned",
        ],
    }


def frontier_ready_row_key(
    url: str,
    *,
    url_id: int,
    frontier_state_id: int | None,
    next_eligible_at: datetime | None,
    priority: int,
    status: str,
    eligible_by_domain: bool,
    suppression_hint: str | None,
    should_render: bool,
    partition_count: int = 1024,
    ready_bucket_seconds: int = 300,
    projection_now: datetime | None = None,
) -> dict[str, object]:
    if isinstance(url_id, bool) or url_id < 1:
        raise ValueError("url_id must be >= 1")
    if frontier_state_id is not None and (isinstance(frontier_state_id, bool) or frontier_state_id < 1):
        raise ValueError("frontier_state_id must be >= 1 when provided")
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ValueError("priority must be an integer")
    if isinstance(partition_count, bool) or partition_count < 1:
        raise ValueError("partition_count must be >= 1")
    if isinstance(ready_bucket_seconds, bool) or ready_bucket_seconds < 1:
        raise ValueError("ready_bucket_seconds must be >= 1")

    canonical_key = canonical_frontier_key(url)
    host = urlsplit(canonical_key).hostname or ""
    canonical_hash = canonical_frontier_hash(canonical_key)
    host_hash = hashlib.sha256(host.encode("utf-8")).hexdigest()
    partition = frontier_host_partition(url, partition_count=partition_count)
    ready_at = next_eligible_at or projection_now or datetime.now(UTC)
    if ready_at.tzinfo is None:
        ready_at = ready_at.replace(tzinfo=UTC)
    ready_at_ms = int(ready_at.timestamp() * 1000)
    ready_bucket = (int(ready_at.timestamp()) // ready_bucket_seconds) * ready_bucket_seconds
    bounded_priority = max(0, min(100, priority))
    flags = 0
    if eligible_by_domain:
        flags |= 1
    if suppression_hint:
        flags |= 2
    if should_render:
        flags |= 4
    if next_eligible_at is not None:
        flags |= 8

    return {
        "profile": "cassandra-rocksdb-inspired-frontier-ready-row-key-v1",
        "source": "scheduler.url_identity.frontier_ready_row_key",
        "storage_model": "compact_hot_queue_ready_row",
        "canonicalization_source": "scheduler.url_identity.canonical_frontier_key",
        "partition_key": {
            "shard_id": partition["partition_id"],
            "ready_bucket": ready_bucket,
        },
        "clustering_key": {
            "next_eligible_at_ms": ready_at_ms,
            "priority_desc": -bounded_priority,
            "url_id": url_id,
        },
        "value_shape": {
            "frontier_state_id": frontier_state_id,
            "url_digest64": canonical_hash[:16],
            "host_hash64": host_hash[:16],
            "score_pack32": bounded_priority,
            "flags16": flags,
        },
        "ready_at_source": "next_eligible_at" if next_eligible_at is not None else "projection_now",
        "raw_url_persisted": False,
        "limitations": [
            "diagnostic_key_only",
            "not_new_durable_queue",
            "not_runtime_storage_engine",
            "not_worker_lease",
            "not_raw_url_store",
        ],
    }


def _normalize_worker_ids(worker_ids: list[str]) -> list[str]:
    workers = sorted({worker_id.strip() for worker_id in worker_ids if worker_id.strip()})
    if not workers:
        raise ValueError("worker_ids must include at least one non-empty worker id")
    return workers


def _validate_replica_count(replica_count: int) -> None:
    if isinstance(replica_count, bool) or replica_count < 1:
        raise ValueError("replica_count must be >= 1")


def _worker_set_hash(*, workers: list[str], ring_version: str, replica_count: int) -> str:
    return hashlib.sha256(
        "\n".join([ring_version, str(replica_count), *workers]).encode("utf-8")
    ).hexdigest()


def _highest_random_weight_worker(
    partition_key: str,
    *,
    workers: list[str],
    ring_version: str,
    replica_count: int,
) -> tuple[str, str]:
    best_worker = workers[0]
    best_score = ""
    for worker in workers:
        for replica in range(replica_count):
            score = hashlib.sha256(
                "\n".join(
                    [
                        "frontier-worker-assignment-v1",
                        ring_version,
                        partition_key,
                        worker,
                        str(replica),
                    ]
                ).encode("utf-8")
            ).hexdigest()
            if score > best_score:
                best_score = score
                best_worker = worker
    return best_worker, best_score


def frontier_url_seen_filter_plan(
    *,
    expected_url_count: int,
    false_positive_rate: float = 0.01,
    shard_count: int = 1,
) -> dict[str, object]:
    if isinstance(expected_url_count, bool) or expected_url_count < 1:
        raise ValueError("expected_url_count must be >= 1")
    if isinstance(false_positive_rate, bool) or not 0 < false_positive_rate < 1:
        raise ValueError("false_positive_rate must be greater than 0 and less than 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    bits_per_key_exact = -math.log(false_positive_rate) / (math.log(2) ** 2)
    hash_function_count = math.ceil(-math.log(false_positive_rate) / math.log(2))
    bit_count = math.ceil(expected_url_count * bits_per_key_exact)
    byte_count = math.ceil(bit_count / 8)
    per_shard_url_count = math.ceil(expected_url_count / shard_count)
    per_shard_bit_count = math.ceil(per_shard_url_count * bits_per_key_exact)
    per_shard_byte_count = math.ceil(per_shard_bit_count / 8)
    bits_per_key = round(bits_per_key_exact, 3)

    return {
        "profile": "redisbloom-rocksdb-inspired-url-seen-filter-plan-v1",
        "source": "scheduler.url_identity.frontier_url_seen_filter_plan",
        "membership_model": "probabilistic_approximate_membership",
        "expected_url_count": expected_url_count,
        "false_positive_rate": false_positive_rate,
        "bits_per_key": bits_per_key,
        "hash_function_count": hash_function_count,
        "bit_count": bit_count,
        "byte_count": byte_count,
        "gibibytes": round(byte_count / (1024**3), 3),
        "shard_count": shard_count,
        "per_shard": {
            "expected_url_count": per_shard_url_count,
            "bit_count": per_shard_bit_count,
            "byte_count": per_shard_byte_count,
            "gibibytes": round(per_shard_byte_count / (1024**3), 6),
        },
        "storage_candidates": [
            {
                "name": "RedisBloom Bloom filter",
                "reserve_command_shape": "BF.RESERVE key error_rate capacity",
                "capacity": expected_url_count,
                "error_rate": false_positive_rate,
                "supports_deletion": False,
            },
            {
                "name": "RedisBloom Cuckoo filter",
                "reserve_command_shape": "CF.RESERVE key capacity",
                "capacity": expected_url_count,
                "supports_deletion": True,
                "caution": "expansion_can_reduce_performance_and_increase_error_rate",
            },
            {
                "name": "RocksDB Bloom filter",
                "configuration_shape": "NewBloomFilterPolicy(bits_per_key)",
                "bits_per_key": bits_per_key,
                "scope": "sst_or_prefix_filter",
            },
        ],
        "limitations": [
            "capacity_plan_only",
            "not_url_seen_store",
            "not_runtime_membership_check",
            "false_positive_possible",
            "not_content_seen_fingerprint",
        ],
    }


def frontier_tiered_seen_filter_plan(
    *,
    expected_url_count: int,
    hot_mutable_url_count: int = 50_000_000,
    false_positive_rate: float = 0.01,
    shard_count: int = 1024,
    sealed_segment_count: int = 256,
) -> dict[str, object]:
    if isinstance(expected_url_count, bool) or expected_url_count < 1:
        raise ValueError("expected_url_count must be >= 1")
    if isinstance(hot_mutable_url_count, bool) or hot_mutable_url_count < 0:
        raise ValueError("hot_mutable_url_count must be >= 0")
    if hot_mutable_url_count > expected_url_count:
        raise ValueError("hot_mutable_url_count must be <= expected_url_count")
    if isinstance(false_positive_rate, bool) or not 0 < false_positive_rate < 1:
        raise ValueError("false_positive_rate must be greater than 0 and less than 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(sealed_segment_count, bool) or sealed_segment_count < 1:
        raise ValueError("sealed_segment_count must be >= 1")

    bloom_bits_per_key_exact = -math.log(false_positive_rate) / (math.log(2) ** 2)
    theoretical_lower_bound_bits_per_key = -math.log2(false_positive_rate)
    ribbon_bits_per_key_exact = max(
        theoretical_lower_bound_bits_per_key,
        bloom_bits_per_key_exact * 0.73,
    )
    xor_bits_per_key_exact = theoretical_lower_bound_bits_per_key * 1.23
    binary_fuse_bits_per_key_exact = theoretical_lower_bound_bits_per_key * 1.13
    hash_function_count = math.ceil(-math.log(false_positive_rate) / math.log(2))
    cold_sealed_url_count = expected_url_count - hot_mutable_url_count

    baseline = _filter_capacity_profile(
        item_count=expected_url_count,
        bits_per_key_exact=bloom_bits_per_key_exact,
        partition_count=shard_count,
        partition_label="shard",
    )
    hot_mutable = _filter_capacity_profile(
        item_count=hot_mutable_url_count,
        bits_per_key_exact=bloom_bits_per_key_exact,
        partition_count=shard_count,
        partition_label="shard",
    )
    ribbon_static = _filter_capacity_profile(
        item_count=cold_sealed_url_count,
        bits_per_key_exact=ribbon_bits_per_key_exact,
        partition_count=sealed_segment_count,
        partition_label="sealed_segment",
    )
    xor_static = _filter_capacity_profile(
        item_count=cold_sealed_url_count,
        bits_per_key_exact=xor_bits_per_key_exact,
        partition_count=sealed_segment_count,
        partition_label="sealed_segment",
    )
    binary_fuse_static = _filter_capacity_profile(
        item_count=cold_sealed_url_count,
        bits_per_key_exact=binary_fuse_bits_per_key_exact,
        partition_count=sealed_segment_count,
        partition_label="sealed_segment",
    )

    recommended_total_bytes = int(hot_mutable["byte_count"]) + int(ribbon_static["byte_count"])
    baseline_bytes = int(baseline["byte_count"])
    saved_bytes = baseline_bytes - recommended_total_bytes

    return {
        "profile": "ribbon-xor-inspired-frontier-tiered-seen-filter-plan-v1",
        "source": "scheduler.url_identity.frontier_tiered_seen_filter_plan",
        "membership_model": "hot_mutable_bloom_plus_cold_static_filters",
        "expected_url_count": expected_url_count,
        "hot_mutable_url_count": hot_mutable_url_count,
        "cold_sealed_url_count": cold_sealed_url_count,
        "false_positive_rate": false_positive_rate,
        "hash_function_count": hash_function_count,
        "theoretical_lower_bound_bits_per_key": round(theoretical_lower_bound_bits_per_key, 3),
        "baseline_all_mutable_bloom": {
            "filter_kind": "mutable_bloom",
            "storage_candidate": "RedisBloom Bloom filter or RocksDB Bloom filter",
            "supports_insertions": True,
            "supports_deletion": False,
            **baseline,
        },
        "hot_mutable_filter": {
            "filter_kind": "mutable_bloom",
            "storage_candidate": "RedisBloom Bloom filter",
            "supports_insertions": True,
            "supports_deletion": False,
            **hot_mutable,
        },
        "sealed_static_filter_candidates": [
            {
                "filter_kind": "rocksdb_ribbon",
                "storage_candidate": "RocksDB Ribbon filter",
                "supports_insertions_after_build": False,
                "rebuild_required_for_new_keys": True,
                "construction_cpu_cost": "higher_than_bloom",
                "temporary_construction_memory_hint_bits_per_key": 230,
                **ribbon_static,
            },
            {
                "filter_kind": "xor",
                "storage_candidate": "Xor filter",
                "supports_insertions_after_build": False,
                "rebuild_required_for_new_keys": True,
                "space_model": "within_23_percent_of_information_theoretic_lower_bound",
                **xor_static,
            },
            {
                "filter_kind": "binary_fuse",
                "storage_candidate": "Binary fuse filter",
                "supports_insertions_after_build": False,
                "rebuild_required_for_new_keys": True,
                "space_model": "within_13_percent_of_information_theoretic_lower_bound",
                **binary_fuse_static,
            },
        ],
        "recommended_tier": {
            "model": "hot_mutable_bloom_plus_sealed_ribbon_segments",
            "hot_fraction": round(hot_mutable_url_count / expected_url_count, 4),
            "sealed_segment_count": sealed_segment_count,
            "total_byte_count": recommended_total_bytes,
            "gibibytes": round(recommended_total_bytes / (1024**3), 3),
            "bytes_saved_vs_all_mutable_bloom": saved_bytes,
            "gibibytes_saved_vs_all_mutable_bloom": round(saved_bytes / (1024**3), 3),
            "relative_byte_saving": round(saved_bytes / baseline_bytes, 4) if baseline_bytes else 0.0,
            "lifecycle": "append_to_hot_mutable_filter_then_seal_checkpointed_segments_as_static_filters",
        },
        "false_positive_budget": {
            "per_million_candidate_urls": math.ceil(1_000_000 * false_positive_rate),
            "per_billion_candidate_urls": math.ceil(1_000_000_000 * false_positive_rate),
            "requires_authoritative_digest_verification_before_permanent_drop": True,
        },
        "dedupe_boundaries": {
            "authoritative_store_required": True,
            "membership_result": "definitely_absent_or_possibly_present",
            "false_positive_action": "verify_against_authoritative_digest_store_before_suppressing",
            "content_seen_fingerprint_separate": True,
            "useful_text_near_duplicate_separate": True,
        },
        "limitations": [
            "capacity_plan_only",
            "not_url_seen_store",
            "not_runtime_membership_check",
            "not_filter_builder",
            "not_sealed_segment_writer",
            "false_positive_possible",
            "static_filters_require_rebuild_for_new_keys",
            "not_content_seen_fingerprint",
            "raw_urls_not_returned",
        ],
    }


def _filter_capacity_profile(
    *,
    item_count: int,
    bits_per_key_exact: float,
    partition_count: int,
    partition_label: str,
) -> dict[str, object]:
    bit_count = math.ceil(item_count * bits_per_key_exact)
    byte_count = math.ceil(bit_count / 8)
    per_partition_item_count = math.ceil(item_count / partition_count) if item_count else 0
    per_partition_bit_count = math.ceil(per_partition_item_count * bits_per_key_exact)
    per_partition_byte_count = math.ceil(per_partition_bit_count / 8)
    return {
        "item_count": item_count,
        "bits_per_key": round(bits_per_key_exact, 3),
        "bit_count": bit_count,
        "byte_count": byte_count,
        "gibibytes": round(byte_count / (1024**3), 3),
        partition_label: {
            "count": partition_count,
            "expected_item_count": per_partition_item_count,
            "bit_count": per_partition_bit_count,
            "byte_count": per_partition_byte_count,
            "gibibytes": round(per_partition_byte_count / (1024**3), 6),
        },
    }


def frontier_cardinality_sketch_plan(
    *,
    expected_url_count: int,
    relative_standard_error: float = 0.01,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_url_count, bool) or expected_url_count < 1:
        raise ValueError("expected_url_count must be >= 1")
    if isinstance(relative_standard_error, bool) or not 0 < relative_standard_error < 1:
        raise ValueError("relative_standard_error must be greater than 0 and less than 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    register_count_exact = (1.04 / relative_standard_error) ** 2
    recommended_lg_k = max(4, math.ceil(math.log2(register_count_exact)))
    register_count = 2**recommended_lg_k
    per_shard_url_count = math.ceil(expected_url_count / shard_count)

    datasketches_hll_4_bytes = math.ceil(register_count * 4 / 8)
    datasketches_hll_6_bytes = math.ceil(register_count * 6 / 8)
    datasketches_hll_8_bytes = register_count
    redis_hyperloglog_bytes = 12 * 1024

    return {
        "profile": "datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1",
        "source": "scheduler.url_identity.frontier_cardinality_sketch_plan",
        "cardinality_model": "approximate_distinct_counting",
        "expected_url_count": expected_url_count,
        "relative_standard_error": relative_standard_error,
        "recommended_lg_k": recommended_lg_k,
        "register_count": register_count,
        "shard_count": shard_count,
        "per_shard": {
            "expected_url_count": per_shard_url_count,
            "datasketches_hll_4_bytes": datasketches_hll_4_bytes,
            "datasketches_hll_6_bytes": datasketches_hll_6_bytes,
            "datasketches_hll_8_bytes": datasketches_hll_8_bytes,
            "redis_hyperloglog_bytes": redis_hyperloglog_bytes,
        },
        "total": {
            "datasketches_hll_4_bytes": datasketches_hll_4_bytes * shard_count,
            "datasketches_hll_6_bytes": datasketches_hll_6_bytes * shard_count,
            "datasketches_hll_8_bytes": datasketches_hll_8_bytes * shard_count,
            "redis_hyperloglog_bytes": redis_hyperloglog_bytes * shard_count,
        },
        "sketch_candidates": [
            {
                "name": "Apache DataSketches HLL_4",
                "lg_k": recommended_lg_k,
                "register_count": register_count,
                "estimated_bytes_per_sketch": datasketches_hll_4_bytes,
                "mergeable": True,
            },
            {
                "name": "Apache DataSketches HLL_6",
                "lg_k": recommended_lg_k,
                "register_count": register_count,
                "estimated_bytes_per_sketch": datasketches_hll_6_bytes,
                "mergeable": True,
            },
            {
                "name": "Apache DataSketches HLL_8",
                "lg_k": recommended_lg_k,
                "register_count": register_count,
                "estimated_bytes_per_sketch": datasketches_hll_8_bytes,
                "mergeable": True,
            },
            {
                "name": "Redis HyperLogLog",
                "standard_error": 0.0081,
                "estimated_bytes_per_sketch": redis_hyperloglog_bytes,
                "mergeable": True,
                "command_shape": "PFADD key element; PFCOUNT key; PFMERGE destkey sourcekey",
            },
        ],
        "limitations": [
            "capacity_plan_only",
            "not_runtime_counter",
            "approximate_estimate",
            "not_url_seen_store",
            "not_deduplication_decision",
        ],
    }


def frontier_hot_queue_storage_plan(
    *,
    expected_active_url_count: int,
    expected_attempt_count: int,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_active_url_count, bool) or expected_active_url_count < 1:
        raise ValueError("expected_active_url_count must be >= 1")
    if isinstance(expected_attempt_count, bool) or expected_attempt_count < 1:
        raise ValueError("expected_attempt_count must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    hot_queue_row_bytes = 96
    attempt_log_row_bytes = 64
    hot_queue_bytes = expected_active_url_count * hot_queue_row_bytes
    attempt_log_bytes = expected_attempt_count * attempt_log_row_bytes
    per_shard_active_url_count = math.ceil(expected_active_url_count / shard_count)
    per_shard_attempt_count = math.ceil(expected_attempt_count / shard_count)

    return {
        "profile": "cassandra-rocksdb-inspired-frontier-hot-queue-storage-plan-v1",
        "source": "scheduler.url_identity.frontier_hot_queue_storage_plan",
        "storage_model": "compact_hot_queue_plus_append_only_attempt_log",
        "expected_active_url_count": expected_active_url_count,
        "expected_attempt_count": expected_attempt_count,
        "shard_count": shard_count,
        "hot_queue": {
            "row_shape": {
                "partition_key": ["shard_id", "ready_bucket"],
                "clustering_columns": ["next_eligible_at_ms", "priority_desc", "url_id"],
                "value_columns": ["frontier_state_id", "url_digest64", "host_hash64", "score_pack32", "flags16"],
            },
            "estimated_row_bytes": hot_queue_row_bytes,
            "estimated_bytes": hot_queue_bytes,
            "gibibytes": round(hot_queue_bytes / (1024**3), 3),
            "per_shard": {
                "expected_active_url_count": per_shard_active_url_count,
                "estimated_bytes": per_shard_active_url_count * hot_queue_row_bytes,
                "gibibytes": round((per_shard_active_url_count * hot_queue_row_bytes) / (1024**3), 6),
            },
        },
        "attempt_log": {
            "row_shape": {
                "partition_key": ["shard_id", "attempt_day"],
                "clustering_columns": ["attempt_id"],
                "value_columns": ["url_id", "status_code16", "result_flags16", "duration_ms32", "evidence_pointer64"],
            },
            "estimated_row_bytes": attempt_log_row_bytes,
            "estimated_bytes": attempt_log_bytes,
            "tebibytes": round(attempt_log_bytes / (1024**4), 3),
            "per_shard": {
                "expected_attempt_count": per_shard_attempt_count,
                "estimated_bytes": per_shard_attempt_count * attempt_log_row_bytes,
                "gibibytes": round((per_shard_attempt_count * attempt_log_row_bytes) / (1024**3), 3),
            },
        },
        "ready_row_key": {
            "partition_key": ["shard_id", "ready_bucket"],
            "clustering_columns": ["next_eligible_at_ms", "priority_desc", "url_id"],
            "estimated_key_bytes": 32,
        },
        "storage_candidates": [
            {
                "name": "Cassandra wide rows",
                "partitioning": "shard_and_ready_bucket",
                "ordering": "clustering_columns",
                "hotspot_mitigation": ["hash_shards", "time_buckets", "bounded_partition_width"],
            },
            {
                "name": "HBase/Bigtable rows",
                "row_key_shape": "shard|ready_bucket|next_eligible_at|priority|url_id",
                "hotspot_mitigation": ["salt_prefix", "host_hash", "bucketed_due_time"],
            },
            {
                "name": "RocksDB LSM key-value",
                "key_shape": "shard|ready_bucket|next_eligible_at|priority|url_id",
                "value_shape": "compact_state_pointer",
            },
        ],
        "limitations": [
            "capacity_plan_only",
            "not_new_durable_queue",
            "not_runtime_storage_engine",
            "not_attempt_retention_policy",
            "not_raw_url_store",
        ],
    }


def frontier_citus_distribution_plan(
    *, expected_url_count: int, expected_attempt_count: int, shard_count: int = 1024, worker_count: int = 32
) -> dict[str, object]:
    if isinstance(expected_url_count, bool) or expected_url_count < 1:
        raise ValueError("expected_url_count must be >= 1")
    if isinstance(expected_attempt_count, bool) or expected_attempt_count < 1:
        raise ValueError("expected_attempt_count must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(worker_count, bool) or worker_count < 1:
        raise ValueError("worker_count must be >= 1")

    urls_per_shard = math.ceil(expected_url_count / shard_count)
    attempts_per_shard = math.ceil(expected_attempt_count / shard_count)
    shards_per_worker = math.ceil(shard_count / worker_count)
    urls_per_worker = math.ceil(expected_url_count / worker_count)
    attempts_per_worker = math.ceil(expected_attempt_count / worker_count)

    distributed_tables = [
        {
            "table": "urls",
            "distribution_column": "host_hash_prefix",
            "distribution_reason": "host_locality_for_frontier_claim_and_politeness",
            "colocation_group": "frontier_host_locality",
            "estimated_rows": expected_url_count,
        },
        {
            "table": "topic_frontier_states",
            "distribution_column": "host_hash_prefix",
            "distribution_reason": "co_locate_url_state_with_ready_queue_and_attempts",
            "colocation_group": "frontier_host_locality",
            "estimated_rows": expected_url_count,
        },
        {
            "table": "frontier_ready_queue",
            "distribution_column": "host_hash_prefix",
            "distribution_reason": "claim_ready_rows_next_to_host_budget_and_url_state",
            "colocation_group": "frontier_host_locality",
            "estimated_rows": expected_url_count,
        },
        {
            "table": "frontier_attempts",
            "distribution_column": "host_hash_prefix",
            "distribution_reason": "commit_attempts_next_to_url_state_and_worker_claim",
            "colocation_group": "frontier_host_locality",
            "estimated_rows": expected_attempt_count,
        },
        {
            "table": "frontier_leases",
            "distribution_column": "host_hash_prefix",
            "distribution_reason": "keep_per_attempt_lease_with_attempt_commit",
            "colocation_group": "frontier_host_locality",
            "estimated_rows": expected_attempt_count,
        },
    ]

    return {
        "profile": "citus-inspired-frontier-distribution-plan-v1",
        "source": "scheduler.url_identity.frontier_citus_distribution_plan",
        "distribution_model": "citus_co_located_frontier_hot_tables_by_host_hash",
        "expected_url_count": expected_url_count,
        "expected_attempt_count": expected_attempt_count,
        "shard_count": shard_count,
        "worker_count": worker_count,
        "primary_distribution_column": "host_hash_prefix",
        "distributed_tables": distributed_tables,
        "reference_table_candidates": [
            "topic_scorer_versions",
            "frontier_strategy_versions",
            "route_packages",
            "domain_route_packages",
            "codebooks",
        ],
        "colocation_groups": [
            {
                "name": "frontier_host_locality",
                "distribution_column": "host_hash_prefix",
                "tables": [row["table"] for row in distributed_tables],
                "local_transaction_goal": "frontier_claim_lease_attempt_commit_without_cross_shard_2pc",
            }
        ],
        "per_shard": {
            "estimated_url_rows": urls_per_shard,
            "estimated_attempt_rows": attempts_per_shard,
        },
        "per_worker": {
            "estimated_shard_count": shards_per_worker,
            "estimated_url_rows": urls_per_worker,
            "estimated_attempt_rows": attempts_per_worker,
        },
        "query_routing_requirements": {
            "frontier_claim_queries_must_include": ["host_hash_prefix", "shard_id"],
            "host_budget_queries_must_include": ["host_hash_prefix", "apex_domain_id"],
            "cross_host_analytics_must_use": "bounded_aggregate_or_materialized_rollup",
            "avoid_broadcast_join": True,
        },
        "rebalance_contract": {
            "physical_rebalance_reference": "citus_rebalance_table_shards",
            "logical_worker_rebalance_reference": "frontier_worker_rebalance_plan",
            "hot_host_escape_hatch": "isolate_large_host_to_dedicated_shard_after_review",
        },
        "id_generation_policy": {
            "future_hot_tables_should_avoid_bigserial": True,
            "candidate_generators": ["snowflake", "xid", "citus_distributed_sequence"],
        },
        "limitations": [
            "capacity_plan_only",
            "not_citus_extension_install",
            "not_distributed_table_migration",
            "not_shard_rebalance_operation",
            "not_application_id_generator",
            "not_cross_shard_foreign_key_validation",
            "not_runtime_query_router",
            "raw_urls_not_returned",
        ],
    }


def frontier_ready_bucket_scan_plan(
    *,
    expected_active_url_count: int,
    ready_window_seconds: int = 86_400,
    ready_bucket_seconds: int = 300,
    shard_count: int = 1024,
    target_page_size: int = 1000,
) -> dict[str, object]:
    if isinstance(expected_active_url_count, bool) or expected_active_url_count < 1:
        raise ValueError("expected_active_url_count must be >= 1")
    if isinstance(ready_window_seconds, bool) or ready_window_seconds < 1:
        raise ValueError("ready_window_seconds must be >= 1")
    if isinstance(ready_bucket_seconds, bool) or ready_bucket_seconds < 1:
        raise ValueError("ready_bucket_seconds must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(target_page_size, bool) or target_page_size < 1:
        raise ValueError("target_page_size must be >= 1")

    ready_bucket_count = math.ceil(ready_window_seconds / ready_bucket_seconds)
    rows_per_bucket_total = math.ceil(expected_active_url_count / ready_bucket_count)
    rows_per_bucket_per_shard = math.ceil(rows_per_bucket_total / shard_count)
    estimated_pages = math.ceil(rows_per_bucket_per_shard / target_page_size)
    ready_row_bytes = 96
    estimated_bucket_shard_bytes = rows_per_bucket_per_shard * ready_row_bytes
    if estimated_pages <= 10:
        scan_status = "bounded"
        scan_reason = "estimated_pages_within_target"
    elif estimated_pages <= 100:
        scan_status = "wide"
        scan_reason = "estimated_pages_above_target"
    else:
        scan_status = "too_wide"
        scan_reason = "increase_shards_or_reduce_ready_bucket_seconds"

    return {
        "profile": "bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1",
        "source": "scheduler.url_identity.frontier_ready_bucket_scan_plan",
        "scan_model": "bounded_ready_bucket_shard_scan",
        "storage_model": "compact_hot_queue_ready_bucket_scan",
        "expected_active_url_count": expected_active_url_count,
        "ready_window_seconds": ready_window_seconds,
        "ready_bucket_seconds": ready_bucket_seconds,
        "ready_bucket_count": ready_bucket_count,
        "shard_count": shard_count,
        "target_page_size": target_page_size,
        "expected_rows_per_ready_bucket_total": rows_per_bucket_total,
        "expected_rows_per_ready_bucket_per_shard": rows_per_bucket_per_shard,
        "estimated_pages_per_ready_bucket_per_shard": estimated_pages,
        "estimated_bytes_per_ready_bucket_per_shard": estimated_bucket_shard_bytes,
        "scan_pressure": {
            "status": scan_status,
            "reason": scan_reason,
            "target_page_size": target_page_size,
            "estimated_pages_per_ready_bucket_per_shard": estimated_pages,
        },
        "row_key_shape": ["shard_id", "ready_bucket", "next_eligible_at_ms", "priority_desc", "url_id"],
        "raw_url_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "uniform_distribution_assumption",
            "not_runtime_queue_scan",
            "not_hotspot_detector",
            "not_worker_lease",
        ],
    }


def frontier_refetch_due_window_plan(
    *,
    expected_revisit_url_count: int,
    due_window_seconds: int = 86_400,
    average_refetch_interval_seconds: int = 604_800,
    ready_bucket_seconds: int = 300,
    shard_count: int = 1024,
    average_due_row_bytes: int = 128,
    target_page_size: int = 1000,
    expected_changed_rate: float = 0.2,
) -> dict[str, object]:
    if isinstance(expected_revisit_url_count, bool) or expected_revisit_url_count < 1:
        raise ValueError("expected_revisit_url_count must be >= 1")
    if isinstance(due_window_seconds, bool) or due_window_seconds < 1:
        raise ValueError("due_window_seconds must be >= 1")
    if isinstance(average_refetch_interval_seconds, bool) or average_refetch_interval_seconds < 1:
        raise ValueError("average_refetch_interval_seconds must be >= 1")
    if isinstance(ready_bucket_seconds, bool) or ready_bucket_seconds < 1:
        raise ValueError("ready_bucket_seconds must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(average_due_row_bytes, bool) or average_due_row_bytes < 1:
        raise ValueError("average_due_row_bytes must be >= 1")
    if isinstance(target_page_size, bool) or target_page_size < 1:
        raise ValueError("target_page_size must be >= 1")
    if isinstance(expected_changed_rate, bool) or not 0 <= expected_changed_rate <= 1:
        raise ValueError("expected_changed_rate must be between 0 and 1")

    raw_due_url_count = math.ceil(
        expected_revisit_url_count * due_window_seconds / average_refetch_interval_seconds
    )
    due_url_count = min(expected_revisit_url_count, raw_due_url_count)
    ready_bucket_count = math.ceil(due_window_seconds / ready_bucket_seconds)
    due_rows_per_bucket_total = math.ceil(due_url_count / ready_bucket_count)
    due_rows_per_bucket_per_shard = math.ceil(due_rows_per_bucket_total / shard_count)
    pages_per_bucket_per_shard = math.ceil(due_rows_per_bucket_per_shard / target_page_size)
    due_index_bytes = due_url_count * average_due_row_bytes
    due_index_bytes_per_shard = math.ceil(due_index_bytes / shard_count)
    fetches_per_second = due_url_count / due_window_seconds
    changed_url_count = int(due_url_count * expected_changed_rate)
    unchanged_url_count = due_url_count - changed_url_count
    if pages_per_bucket_per_shard <= 10:
        pressure_status = "bounded"
        pressure_reason = "estimated_pages_within_target"
    elif pages_per_bucket_per_shard <= 100:
        pressure_status = "wide"
        pressure_reason = "estimated_pages_above_target"
    else:
        pressure_status = "too_wide"
        pressure_reason = "reduce_ready_bucket_seconds_or_increase_shards"

    return {
        "profile": "nutch-stormcrawler-inspired-frontier-refetch-due-window-plan-v1",
        "source": "scheduler.url_identity.frontier_refetch_due_window_plan",
        "refetch_model": "crawldb_fetch_time_plus_ready_bucket_due_window",
        "external_references": [
            "nutch_fetchschedule_shouldfetch_fetch_time_interval",
            "nutch_adaptive_fetchschedule_changed_notmodified_interval_adjustment",
            "stormcrawler_status_stream_next_fetch_date",
        ],
        "expected_revisit_url_count": expected_revisit_url_count,
        "due_window_seconds": due_window_seconds,
        "average_refetch_interval_seconds": average_refetch_interval_seconds,
        "ready_bucket_seconds": ready_bucket_seconds,
        "ready_bucket_count": ready_bucket_count,
        "shard_count": shard_count,
        "average_due_row_bytes": average_due_row_bytes,
        "target_page_size": target_page_size,
        "expected_changed_rate": expected_changed_rate,
        "estimated_due_url_count": due_url_count,
        "estimated_due_url_fraction": round(due_url_count / expected_revisit_url_count, 6),
        "estimated_refetches_per_second": round(fetches_per_second, 3),
        "estimated_due_index_bytes": due_index_bytes,
        "estimated_due_index_gibibytes": round(due_index_bytes / (1024**3), 3),
        "estimated_changed_url_count": changed_url_count,
        "estimated_unchanged_url_count": unchanged_url_count,
        "ready_bucket_scan": {
            "estimated_due_rows_per_ready_bucket_total": due_rows_per_bucket_total,
            "estimated_due_rows_per_ready_bucket_per_shard": due_rows_per_bucket_per_shard,
            "estimated_pages_per_ready_bucket_per_shard": pages_per_bucket_per_shard,
            "scan_pressure": {
                "status": pressure_status,
                "reason": pressure_reason,
                "target_page_size": target_page_size,
            },
        },
        "per_shard": {
            "estimated_due_url_count": math.ceil(due_url_count / shard_count),
            "estimated_due_index_bytes": due_index_bytes_per_shard,
            "estimated_due_index_mibibytes": round(due_index_bytes_per_shard / (1024**2), 3),
            "estimated_refetches_per_second": round(fetches_per_second / shard_count, 3),
        },
        "adaptive_refetch_state": {
            "current_runtime_source": "FrontierStrategyDescriptor.refetch_policy",
            "current_due_field": "topic_frontier_states.next_eligible_at",
            "current_revisit_field": "topic_frontier_states.revisit_after",
            "future_changed_signal_sources": [
                "http_304_not_modified",
                "etag_last_modified_validator",
                "payload_digest_or_readable_text_signature_delta",
            ],
            "interval_adjustment_inputs": [
                "changed",
                "not_modified",
                "host_specific_min_interval",
                "host_specific_max_interval",
                "topic_priority_floor",
            ],
        },
        "due_row_shape": {
            "keys": ["shard_id", "ready_bucket", "next_eligible_at_ms", "topic_score_bucket", "url_id"],
            "values": [
                "crawl_status",
                "revisit_hint",
                "refetch_interval_bucket",
                "last_fetch_status_bucket",
                "content_signature_prefix",
                "host_hash_prefix",
            ],
            "raw_url_persisted": False,
            "payload_persisted": False,
            "raw_page_text_persisted": False,
        },
        "runtime_mapping": {
            "current_tables": ["topic_frontier_states", "frontier_ready_queue", "frontier_attempts"],
            "selection_gate": "next_eligible_at_less_than_or_equal_now_before_ready_row_claim",
            "ready_queue_sync": "bounded_projection_sync_or_background_maintenance",
        },
        "limitations": [
            "capacity_plan_only",
            "not_adaptive_fetchschedule_runtime",
            "not_status_stream_runtime",
            "not_runtime_due_window_scanner",
            "not_ready_queue_mutation",
            "not_http_validator",
            "not_content_change_detector",
            "not_frontier_claim",
            "not_worker_lease",
            "raw_urls_not_returned",
            "payload_bytes_not_read",
        ],
    }


def frontier_topic_velocity_recrawl_plan(
    *,
    expected_topic_site_pair_count: int = 10_000_000,
    velocity_observation_window_hours: int = 168,
    high_band_fraction: float = 0.05,
    medium_band_fraction: float = 0.20,
    low_band_fraction: float = 0.50,
    high_band_interval_hours: int = 1,
    medium_band_interval_hours: int = 6,
    low_band_interval_hours: int = 24,
    stale_band_interval_hours: int = 168,
    recrawl_decision_row_bytes: int = 128,
    velocity_history_row_bytes: int = 64,
    shard_count: int = 1024,
) -> dict[str, object]:
    """Topic-velocity-driven adaptive recrawl interval capacity plan.

    Maps each (site, topic) pair to one of four recrawl bands based on
    topic_velocity = number of new topic-matching URLs observed at the
    site within the past velocity_observation_window_hours:

      - high: topic activity is fresh; recrawl every high_band_interval
      - medium: regular topic activity; recrawl every medium_band_interval
      - low: occasional topic activity; recrawl every low_band_interval
      - stale: no recent topic activity; recrawl every stale_band_interval

    Distinct from content-change-based AdaptiveFetchSchedule
    (Nutch / StormCrawler / capture_http_validator_coverage_profile):
    the band is selected from TOPIC productivity at the site, not from
    per-URL content change rate. This is exactly the "定期搜索爬取该
    网站中我需要的主题信息" loop in the WebArchiver three-pillar goal.

    This is a metadata-only capacity profile. It does not select bands
    at runtime, does not recrawl any URL, does not mutate any
    topic_frontier_state, and does not write any decision log row.
    """
    if isinstance(expected_topic_site_pair_count, bool) or expected_topic_site_pair_count < 1:
        raise ValueError("expected_topic_site_pair_count must be >= 1")
    if isinstance(velocity_observation_window_hours, bool) or velocity_observation_window_hours < 1:
        raise ValueError("velocity_observation_window_hours must be >= 1")
    for name, value in (
        ("high_band_fraction", high_band_fraction),
        ("medium_band_fraction", medium_band_fraction),
        ("low_band_fraction", low_band_fraction),
    ):
        if isinstance(value, bool) or not 0 <= value <= 1:
            raise ValueError(f"{name} must be >= 0 and <= 1")
    if high_band_fraction + medium_band_fraction + low_band_fraction > 1:
        raise ValueError(
            "high_band_fraction + medium_band_fraction + low_band_fraction must be <= 1"
        )
    for name, value in (
        ("high_band_interval_hours", high_band_interval_hours),
        ("medium_band_interval_hours", medium_band_interval_hours),
        ("low_band_interval_hours", low_band_interval_hours),
        ("stale_band_interval_hours", stale_band_interval_hours),
    ):
        if isinstance(value, bool) or value < 1:
            raise ValueError(f"{name} must be >= 1")
    if not (
        high_band_interval_hours
        <= medium_band_interval_hours
        <= low_band_interval_hours
        <= stale_band_interval_hours
    ):
        raise ValueError(
            "band intervals must be non-decreasing: high <= medium <= low <= stale"
        )
    if isinstance(recrawl_decision_row_bytes, bool) or recrawl_decision_row_bytes < 1:
        raise ValueError("recrawl_decision_row_bytes must be >= 1")
    if isinstance(velocity_history_row_bytes, bool) or velocity_history_row_bytes < 1:
        raise ValueError("velocity_history_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    stale_band_fraction = round(1 - high_band_fraction - medium_band_fraction - low_band_fraction, 6)

    high_band_count = int(expected_topic_site_pair_count * high_band_fraction)
    medium_band_count = int(expected_topic_site_pair_count * medium_band_fraction)
    low_band_count = int(expected_topic_site_pair_count * low_band_fraction)
    stale_band_count = expected_topic_site_pair_count - high_band_count - medium_band_count - low_band_count

    def _events_per_day(count: int, interval_hours: int) -> float:
        return round(count * 24 / interval_hours, 3)

    high_events_per_day = _events_per_day(high_band_count, high_band_interval_hours)
    medium_events_per_day = _events_per_day(medium_band_count, medium_band_interval_hours)
    low_events_per_day = _events_per_day(low_band_count, low_band_interval_hours)
    stale_events_per_day = _events_per_day(stale_band_count, stale_band_interval_hours)
    total_events_per_day = round(
        high_events_per_day + medium_events_per_day + low_events_per_day + stale_events_per_day, 3
    )

    decision_log_bytes_per_day = int(total_events_per_day * recrawl_decision_row_bytes)
    velocity_history_total_bytes = expected_topic_site_pair_count * velocity_history_row_bytes
    velocity_history_bytes_per_shard = math.ceil(velocity_history_total_bytes / shard_count)
    decision_log_bytes_per_day_per_shard = math.ceil(decision_log_bytes_per_day / shard_count)

    return {
        "profile": "ache-crawl4ai-inspired-frontier-topic-velocity-recrawl-plan-v1",
        "source": "scheduler.url_identity.frontier_topic_velocity_recrawl_plan",
        "recrawl_model": "site_topic_pair_velocity_band_selects_recrawl_interval",
        "external_references": [
            "ache_focused_crawler_topic_relevance",
            "crawl4ai_topic_driven_crawl_window",
            "google_crawl_budget_topic_freshness",
            "nutch_adaptive_fetchschedule_change_signal",
        ],
        "expected_topic_site_pair_count": expected_topic_site_pair_count,
        "velocity_observation_window_hours": velocity_observation_window_hours,
        "bands": {
            "high": {
                "fraction": high_band_fraction,
                "count": high_band_count,
                "interval_hours": high_band_interval_hours,
                "events_per_day": high_events_per_day,
                "selection_signal": "topic_match_url_count_in_observation_window_above_high_threshold",
            },
            "medium": {
                "fraction": medium_band_fraction,
                "count": medium_band_count,
                "interval_hours": medium_band_interval_hours,
                "events_per_day": medium_events_per_day,
                "selection_signal": "topic_match_url_count_in_observation_window_between_medium_and_high",
            },
            "low": {
                "fraction": low_band_fraction,
                "count": low_band_count,
                "interval_hours": low_band_interval_hours,
                "events_per_day": low_events_per_day,
                "selection_signal": "topic_match_url_count_in_observation_window_between_low_and_medium",
            },
            "stale": {
                "fraction": stale_band_fraction,
                "count": stale_band_count,
                "interval_hours": stale_band_interval_hours,
                "events_per_day": stale_events_per_day,
                "selection_signal": "topic_match_url_count_in_observation_window_at_or_below_stale_threshold",
            },
        },
        "total_recrawl_events_per_day": total_events_per_day,
        "decision_log": {
            "row_bytes": recrawl_decision_row_bytes,
            "bytes_per_day": decision_log_bytes_per_day,
            "gibibytes_per_day": round(decision_log_bytes_per_day / (1024**3), 3),
            "row_shape": [
                "site_id",
                "topic_id",
                "selected_band",
                "next_recrawl_at",
                "topic_velocity_signal_bucket",
                "decision_day",
                "policy_version",
            ],
            "raw_url_persisted": False,
            "raw_topic_text_persisted": False,
        },
        "velocity_history": {
            "row_bytes": velocity_history_row_bytes,
            "row_count": expected_topic_site_pair_count,
            "total_bytes": velocity_history_total_bytes,
            "total_gibibytes": round(velocity_history_total_bytes / (1024**3), 3),
            "row_shape": [
                "site_id",
                "topic_id",
                "topic_match_count_in_window",
                "last_observation_at",
                "current_band",
            ],
            "observation_window_seconds": velocity_observation_window_hours * 3600,
        },
        "topic_velocity_contract": {
            "additive_to_content_change_adaptive_refetch": True,
            "band_chosen_per_site_topic_pair_not_per_url": True,
            "band_change_does_not_recrawl_immediately_only_changes_next_interval": True,
            "host_budget_and_robots_policy_still_apply": True,
            "reviewer_can_pin_band_for_audit": True,
        },
        "complement_with": {
            "frontier_refetch_due_window_plan": (
                "content_change_adaptive_refetch_band_per_url_remains_orthogonal_to_topic_velocity_band"
            ),
            "saved_information_yield_plan": (
                "high_band_pairs_drive_more_ai_extracted_record_volume"
            ),
            "tier_readiness_plan": (
                "high_band_pairs_more_likely_to_trigger_tier_a_or_tier_l_promotion"
            ),
            "topic_link_graph_compression_capacity_plan": (
                "topic_velocity_band_can_be_aggregated_offline_into_per_site_topic_authority_signal"
            ),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "site_id_plus_topic_id_hash",
            "velocity_history_bytes_per_shard": velocity_history_bytes_per_shard,
            "decision_log_bytes_per_day_per_shard": decision_log_bytes_per_day_per_shard,
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_band_selector",
            "not_runtime_recrawl_executor",
            "not_velocity_history_writer",
            "not_decision_log_writer",
            "not_topic_frontier_state_mutation",
            "not_replacement_for_content_change_adaptive_refetch",
            "not_host_budget_decision",
            "not_robots_policy_decision",
            "raw_urls_not_returned",
            "raw_topic_text_not_returned",
            "raw_site_identifiers_not_returned",
        ],
    }


def frontier_opic_cash_capacity_plan(
    *,
    expected_url_count: int,
    expected_fetches_per_day: int = 100_000_000,
    average_outlinks_per_fetch: int = 40,
    average_cash_state_row_bytes: int = 96,
    average_propagation_event_row_bytes: int = 64,
    propagation_event_retention_days: int = 3,
    cash_priority_bucket_count: int = 64,
    shard_count: int = 4096,
    target_updates_per_second_per_shard: int = 500,
) -> dict[str, object]:
    if isinstance(expected_url_count, bool) or expected_url_count < 1:
        raise ValueError("expected_url_count must be >= 1")
    if isinstance(expected_fetches_per_day, bool) or expected_fetches_per_day < 1:
        raise ValueError("expected_fetches_per_day must be >= 1")
    if isinstance(average_outlinks_per_fetch, bool) or average_outlinks_per_fetch < 0:
        raise ValueError("average_outlinks_per_fetch must be >= 0")
    if isinstance(average_cash_state_row_bytes, bool) or average_cash_state_row_bytes < 1:
        raise ValueError("average_cash_state_row_bytes must be >= 1")
    if isinstance(average_propagation_event_row_bytes, bool) or average_propagation_event_row_bytes < 1:
        raise ValueError("average_propagation_event_row_bytes must be >= 1")
    if isinstance(propagation_event_retention_days, bool) or propagation_event_retention_days < 1:
        raise ValueError("propagation_event_retention_days must be >= 1")
    if isinstance(cash_priority_bucket_count, bool) or cash_priority_bucket_count < 1:
        raise ValueError("cash_priority_bucket_count must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(target_updates_per_second_per_shard, bool) or target_updates_per_second_per_shard < 1:
        raise ValueError("target_updates_per_second_per_shard must be >= 1")

    daily_propagation_event_count = expected_fetches_per_day * average_outlinks_per_fetch
    retained_propagation_event_count = daily_propagation_event_count * propagation_event_retention_days
    cash_state_bytes = expected_url_count * average_cash_state_row_bytes
    propagation_event_bytes = retained_propagation_event_count * average_propagation_event_row_bytes
    priority_bucket_row_count = shard_count * cash_priority_bucket_count
    average_priority_bucket_row_bytes = 64
    priority_bucket_bytes = priority_bucket_row_count * average_priority_bucket_row_bytes
    total_bytes = cash_state_bytes + propagation_event_bytes + priority_bucket_bytes
    propagation_updates_per_second = daily_propagation_event_count / 86_400
    propagation_updates_per_second_per_shard = propagation_updates_per_second / shard_count
    pressure_status = (
        "bounded"
        if propagation_updates_per_second_per_shard <= target_updates_per_second_per_shard
        else "over_target"
    )
    pressure_reason = (
        "estimated_updates_within_target"
        if pressure_status == "bounded"
        else "increase_shards_reduce_fetch_rate_or_compact_outlink_events"
    )

    return {
        "profile": "opic-nutch-inspired-frontier-cash-capacity-plan-v1",
        "source": "scheduler.url_identity.frontier_opic_cash_capacity_plan",
        "importance_model": "online_page_importance_cash_state_without_link_matrix",
        "external_references": [
            "opic_adaptive_online_page_importance_computation",
            "apache_nutch_opicscoringfilter",
        ],
        "expected_url_count": expected_url_count,
        "expected_fetches_per_day": expected_fetches_per_day,
        "average_outlinks_per_fetch": average_outlinks_per_fetch,
        "estimated_daily_propagation_event_count": daily_propagation_event_count,
        "propagation_event_retention_days": propagation_event_retention_days,
        "estimated_retained_propagation_event_count": retained_propagation_event_count,
        "cash_priority_bucket_count": cash_priority_bucket_count,
        "estimated_priority_bucket_row_count": priority_bucket_row_count,
        "storage_estimate": {
            "average_cash_state_row_bytes": average_cash_state_row_bytes,
            "estimated_cash_state_bytes": cash_state_bytes,
            "average_propagation_event_row_bytes": average_propagation_event_row_bytes,
            "estimated_propagation_event_bytes": propagation_event_bytes,
            "average_priority_bucket_row_bytes": average_priority_bucket_row_bytes,
            "estimated_priority_bucket_bytes": priority_bucket_bytes,
            "estimated_total_bytes": total_bytes,
            "estimated_total_gibibytes": round(total_bytes / (1024**3), 3),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "target_url_id_hash",
            "estimated_cash_state_rows_per_shard": math.ceil(expected_url_count / shard_count),
            "estimated_propagation_events_per_shard_per_day": math.ceil(
                daily_propagation_event_count / shard_count
            ),
            "estimated_updates_per_second": round(propagation_updates_per_second, 3),
            "estimated_updates_per_second_per_shard": round(propagation_updates_per_second_per_shard, 3),
            "target_updates_per_second_per_shard": target_updates_per_second_per_shard,
            "update_pressure": {"status": pressure_status, "reason": pressure_reason},
        },
        "cash_state_row_shape": {
            "keys": ["url_id", "opic_shard_id"],
            "values": [
                "opic_cash_fixed_point",
                "cash_bucket",
                "last_cash_update_day",
                "last_distributed_fetch_id",
                "incoming_update_count_bucket",
                "topic_score_bucket",
                "priority_score_bucket",
            ],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
            "outlink_list_persisted": False,
        },
        "propagation_event_shape": {
            "keys": ["source_fetch_day", "target_url_id", "source_url_id_hash_prefix"],
            "values": [
                "distributed_cash_delta_fixed_point",
                "source_outlink_count_bucket",
                "source_topic_score_bucket",
                "source_capture_status_bucket",
            ],
            "raw_source_url_persisted": False,
            "raw_target_url_persisted": False,
            "anchor_text_persisted": False,
        },
        "scheduling_contract": {
            "importance_signal": "opic_cash_bucket_as_additive_priority_feature",
            "selection_boundary": "future_feature_only_before_manual_strategy_activation",
            "priority_integration": "manual_strategy_descriptor_weight_required",
            "topic_score_boundary": "opic_cash_never_overrides_topic_suppression_or_host_budget",
        },
        "runtime_mapping": {
            "current_sources": [
                "topic_link_edges",
                "topic_link_observations",
                "frontier_attempts",
                "topic_frontier_states",
                "frontier_ready_queue",
            ],
            "current_gaps": [
                "opic_cash_not_persisted",
                "outlink_cash_delta_not_materialized",
                "priority_formula_does_not_include_opic_cash",
                "no_adaptive_opic_window_runtime",
            ],
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_opic_scoring_filter",
            "not_cash_propagation_job",
            "not_priority_mutation",
            "not_full_link_matrix_store",
            "not_pagerank_batch_job",
            "not_frontier_claim",
            "not_crawler_execution",
            "not_strategy_activation",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
            "outlink_lists_not_returned",
        ],
    }


def frontier_exploration_bandit_plan(
    *,
    expected_frontier_decision_count_per_day: int = 1_000_000_000,
    exploration_arm_count: int = 6,
    initial_exploration_rate: float = 0.20,
    exploration_rate_decay_per_week: float = 0.95,
    exploration_window_weeks: int = 52,
    logged_bandit_row_bytes: int = 96,
    arm_reward_history_row_bytes: int = 64,
    shard_count: int = 1024,
) -> dict[str, object]:
    """Open-Bandit / Vowpal-Wabbit-inspired frontier exploration policy plan.

    Sizes the off-policy logged-bandit feedback layer that lets the
    frontier learn which scheduling strategy descriptor (BFS, DFS,
    best-first by topic_score, best-first by branch_yield, OPIC cash,
    revisit-priority, etc.) yields the best reward per (topic, host)
    context, under a decaying epsilon-greedy exploration rate.

    This is a metadata-only capacity profile. It does not select arms
    at runtime, does not write any logged-bandit row, and does not
    promote any strategy descriptor; it only sizes the
    `action:cost:propensity:context` log + the per-arm reward history
    that would be needed to run open-policy evaluation later.
    """
    if isinstance(expected_frontier_decision_count_per_day, bool) or expected_frontier_decision_count_per_day < 1:
        raise ValueError("expected_frontier_decision_count_per_day must be >= 1")
    if isinstance(exploration_arm_count, bool) or exploration_arm_count < 2:
        raise ValueError("exploration_arm_count must be >= 2")
    if isinstance(initial_exploration_rate, bool) or not 0 < initial_exploration_rate <= 1:
        raise ValueError("initial_exploration_rate must be > 0 and <= 1")
    if isinstance(exploration_rate_decay_per_week, bool) or not 0 < exploration_rate_decay_per_week <= 1:
        raise ValueError("exploration_rate_decay_per_week must be > 0 and <= 1")
    if isinstance(exploration_window_weeks, bool) or exploration_window_weeks < 1:
        raise ValueError("exploration_window_weeks must be >= 1")
    if isinstance(logged_bandit_row_bytes, bool) or logged_bandit_row_bytes < 1:
        raise ValueError("logged_bandit_row_bytes must be >= 1")
    if isinstance(arm_reward_history_row_bytes, bool) or arm_reward_history_row_bytes < 1:
        raise ValueError("arm_reward_history_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    logged_bandit_bytes_per_day = expected_frontier_decision_count_per_day * logged_bandit_row_bytes
    logged_bandit_bytes_per_week = logged_bandit_bytes_per_day * 7
    logged_bandit_bytes_per_shard_per_day = math.ceil(logged_bandit_bytes_per_day / shard_count)

    # Per-arm reward history: one row per arm per day per shard.
    arm_reward_history_rows_per_week = exploration_arm_count * 7 * shard_count
    arm_reward_history_bytes_per_week = arm_reward_history_rows_per_week * arm_reward_history_row_bytes

    exploration_rate_schedule: list[dict[str, object]] = []
    rate = initial_exploration_rate
    final_rate = rate
    for week in range(exploration_window_weeks):
        exploration_rate_schedule.append(
            {
                "week": week,
                "exploration_rate": round(rate, 6),
                "exploitation_rate": round(1 - rate, 6),
            }
        )
        rate *= exploration_rate_decay_per_week
        final_rate = rate

    return {
        "profile": "open-bandit-vowpal-wabbit-inspired-frontier-exploration-bandit-plan-v1",
        "source": "scheduler.url_identity.frontier_exploration_bandit_plan",
        "bandit_model": (
            "epsilon_greedy_decaying_off_policy_logged_bandit_over_strategy_descriptor_arms"
        ),
        "external_references": [
            "open_bandit_pipeline_action_cost_propensity_logged_feedback",
            "vowpal_wabbit_contextual_bandit_warm_start",
            "google_thompson_sampling_for_crawl_priority",
        ],
        "expected_frontier_decision_count_per_day": expected_frontier_decision_count_per_day,
        "exploration_arm_count": exploration_arm_count,
        "exploration_arm_kinds": [
            "bfs_breadth_first",
            "dfs_depth_first",
            "best_first_by_topic_score",
            "best_first_by_branch_yield",
            "best_first_by_opic_cash",
            "best_first_by_revisit_priority",
        ],
        "logged_bandit_layer": {
            "row_bytes": logged_bandit_row_bytes,
            "rows_per_day": expected_frontier_decision_count_per_day,
            "bytes_per_day": logged_bandit_bytes_per_day,
            "gibibytes_per_day": round(logged_bandit_bytes_per_day / (1024**3), 3),
            "bytes_per_week": logged_bandit_bytes_per_week,
            "tebibytes_per_week": round(logged_bandit_bytes_per_week / (1024**4), 3),
            "row_shape": [
                "decision_day_plus_shard",
                "frontier_decision_id_hash_prefix",
                "context_bucket_topic_score_and_host_band",
                "selected_arm_id",
                "propensity_bucket",
                "observed_reward_bucket",
                "policy_version",
            ],
            "raw_url_persisted": False,
            "raw_arm_definition_persisted": False,
        },
        "arm_reward_history": {
            "row_bytes": arm_reward_history_row_bytes,
            "rows_per_week": arm_reward_history_rows_per_week,
            "bytes_per_week": arm_reward_history_bytes_per_week,
            "mibibytes_per_week": round(arm_reward_history_bytes_per_week / (1024**2), 3),
            "row_shape": [
                "arm_id",
                "decision_day_plus_shard",
                "selected_count_bucket",
                "average_reward_bucket",
                "exploration_rate_bucket",
                "policy_version",
            ],
            "aggregation_kind": "per_arm_per_day_per_shard_bucketed_counts_and_rewards",
        },
        "exploration_rate_schedule": exploration_rate_schedule,
        "exploration_rate_final": round(final_rate, 6),
        "bandit_contract": {
            "exploration_is_epsilon_greedy_decaying_weekly": True,
            "exploitation_is_top_arm_by_average_reward_within_context": True,
            "promotion_to_new_default_strategy_descriptor_requires_reviewer_approval": True,
            "off_policy_evaluation_uses_propensity_score": True,
            "arm_set_is_versioned_no_destructive_arm_removal": True,
            "reward_signal_combines_topic_yield_and_capture_acceptance_and_revisit_pressure": True,
            "host_budget_and_robots_policy_still_apply_per_decision": True,
        },
        "complement_with": {
            "frontier_ranking_feedback_readiness_profile": (
                "ranking_feedback_observation_is_used_as_reward_signal_for_this_bandit"
            ),
            "topic_velocity_recrawl_plan": (
                "topic_velocity_band_is_a_context_feature_for_bandit_arms"
            ),
            "frontier_opic_cash_capacity_plan": (
                "opic_cash_is_one_of_the_arm_kinds_best_first_by_opic_cash"
            ),
            "frontier_reward_training_snapshot_manifest_plan": (
                "manifest_plan_governs_exporting_this_logged_bandit_for_offline_training"
            ),
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "decision_day_plus_shard_id",
            "logged_bandit_bytes_per_shard_per_day": logged_bandit_bytes_per_shard_per_day,
            "logged_bandit_mibibytes_per_shard_per_day": round(
                logged_bandit_bytes_per_shard_per_day / (1024**2), 3
            ),
        },
        "limitations": [
            "capacity_plan_only",
            "contract_plan_only",
            "not_runtime_arm_selector",
            "not_runtime_reward_writer",
            "not_runtime_policy_executor",
            "not_off_policy_evaluation_runtime",
            "not_strategy_descriptor_promotion_decision",
            "not_replacement_for_frontier_runner",
            "not_replacement_for_topic_review_scorer_promotion",
            "raw_urls_not_returned",
            "raw_arm_definition_not_returned",
            "raw_reward_signal_not_returned",
            "raw_context_features_not_returned",
        ],
    }


def frontier_system_storage_envelope_summary(
    *,
    expected_url_count: int = 1_000_000_000,
    expected_arc_count: int = 100_000_000_000,
    expected_topic_site_pair_count: int = 10_000_000,
    expected_frontier_decision_count_per_day: int = 1_000_000_000,
    expected_topic_frontier_state_row_bytes: int = 256,
    expected_frontier_ready_queue_row_bytes: int = 192,
    naive_arc_row_bytes: int = 64,
    varint_arc_bytes: int = 6,
    webgraph_arc_bits: int = 4,
    vertex_index_row_bytes: int = 16,
    topic_velocity_history_row_bytes: int = 64,
    logged_bandit_row_bytes: int = 96,
    arm_reward_history_row_bytes: int = 64,
    bandit_arm_count: int = 6,
    bandit_window_days: int = 7,
    shard_count: int = 1024,
) -> dict[str, object]:
    """Aggregate operator view of frontier-side storage at billion-scale.

    Parallel to capture_system_storage_envelope_summary but for the
    frontier subsystem. Surfaces five independent storage layers
    against a single expected_url_count / arc_count / pair_count /
    decision_count_per_day baseline:

      A. URL state (topic_frontier_states + frontier_ready_queue
         hot rows; sized via row_bytes per URL).
      B. link graph (per topic_link_graph_compression_capacity_plan -
         naive vs varint vs webgraph BV - default reported uses the
         varint_delta_arc_stream representation that matches the
         existing arc-stream API surface).
      C. topic velocity history (per frontier_topic_velocity_recrawl_plan).
      D. logged bandit (per frontier_exploration_bandit_plan, sized
         for bandit_window_days of decision + arm history).
      E. attempt retention (sized as a reminder pointer; the actual
         retention/compaction policy lives in
         frontier_attempt_retention_plan and is reported here without
         re-computation).

    This is a metadata-only operator view. It does not run any
    underlying plan helper; it only sums the per-layer sizes an
    operator would compute by reading each plan endpoint individually.
    """
    if isinstance(expected_url_count, bool) or expected_url_count < 1:
        raise ValueError("expected_url_count must be >= 1")
    if isinstance(expected_arc_count, bool) or expected_arc_count < 1:
        raise ValueError("expected_arc_count must be >= 1")
    if expected_arc_count < expected_url_count:
        raise ValueError("expected_arc_count must be >= expected_url_count")
    if isinstance(expected_topic_site_pair_count, bool) or expected_topic_site_pair_count < 1:
        raise ValueError("expected_topic_site_pair_count must be >= 1")
    if isinstance(expected_frontier_decision_count_per_day, bool) or expected_frontier_decision_count_per_day < 1:
        raise ValueError("expected_frontier_decision_count_per_day must be >= 1")
    for name, value in (
        ("expected_topic_frontier_state_row_bytes", expected_topic_frontier_state_row_bytes),
        ("expected_frontier_ready_queue_row_bytes", expected_frontier_ready_queue_row_bytes),
        ("naive_arc_row_bytes", naive_arc_row_bytes),
        ("varint_arc_bytes", varint_arc_bytes),
        ("webgraph_arc_bits", webgraph_arc_bits),
        ("vertex_index_row_bytes", vertex_index_row_bytes),
        ("topic_velocity_history_row_bytes", topic_velocity_history_row_bytes),
        ("logged_bandit_row_bytes", logged_bandit_row_bytes),
        ("arm_reward_history_row_bytes", arm_reward_history_row_bytes),
    ):
        if isinstance(value, bool) or value < 1:
            raise ValueError(f"{name} must be >= 1")
    if isinstance(bandit_arm_count, bool) or bandit_arm_count < 2:
        raise ValueError("bandit_arm_count must be >= 2")
    if isinstance(bandit_window_days, bool) or bandit_window_days < 1:
        raise ValueError("bandit_window_days must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    # ---- layer A: URL state ----
    a_topic_state_bytes = expected_url_count * expected_topic_frontier_state_row_bytes
    a_ready_queue_bytes = expected_url_count * expected_frontier_ready_queue_row_bytes
    a_total_bytes = a_topic_state_bytes + a_ready_queue_bytes

    # ---- layer B: link graph (varint stream as default; show all three) ----
    b_naive_bytes = expected_arc_count * naive_arc_row_bytes
    b_varint_bytes = expected_arc_count * varint_arc_bytes
    b_webgraph_bits = expected_arc_count * webgraph_arc_bits
    b_webgraph_bytes = math.ceil(b_webgraph_bits / 8)
    b_vertex_index_bytes = expected_url_count * vertex_index_row_bytes
    b_after_bytes = b_varint_bytes + b_vertex_index_bytes  # default representation = varint
    b_baseline_bytes = b_naive_bytes + b_vertex_index_bytes
    b_savings_bytes = b_baseline_bytes - b_after_bytes

    # ---- layer C: topic velocity history ----
    c_total_bytes = expected_topic_site_pair_count * topic_velocity_history_row_bytes

    # ---- layer D: logged bandit ----
    d_decision_bytes = expected_frontier_decision_count_per_day * logged_bandit_row_bytes * bandit_window_days
    d_arm_reward_bytes = (
        bandit_arm_count * bandit_window_days * shard_count * arm_reward_history_row_bytes
    )
    d_total_bytes = d_decision_bytes + d_arm_reward_bytes

    aggregate_bytes = a_total_bytes + b_after_bytes + c_total_bytes + d_total_bytes
    aggregate_bytes_per_shard = math.ceil(aggregate_bytes / shard_count)

    return {
        "profile": "webarchiver-frontier-system-storage-envelope-summary-v1",
        "source": "scheduler.url_identity.frontier_system_storage_envelope_summary",
        "summary_model": (
            "five_independent_layers_url_state_link_graph_topic_velocity_logged_bandit_attempt_retention_each_with_own_baseline"
        ),
        "expected_url_count": expected_url_count,
        "expected_arc_count": expected_arc_count,
        "expected_topic_site_pair_count": expected_topic_site_pair_count,
        "expected_frontier_decision_count_per_day": expected_frontier_decision_count_per_day,
        "layers": [
            {
                "layer": "a_url_state",
                "underlying_plan_profiles": [
                    "topic_frontier_states_table_orm_row",
                    "frontier_ready_queue_hot_row",
                ],
                "topic_frontier_state_bytes": a_topic_state_bytes,
                "ready_queue_hot_bytes": a_ready_queue_bytes,
                "total_bytes": a_total_bytes,
                "total_pebibytes": round(a_total_bytes / (1024**5), 3),
            },
            {
                "layer": "b_link_graph",
                "underlying_plan_profiles": [
                    "webgraph-inspired-topic-link-graph-compression-capacity-plan-v1",
                    "webgraph-inspired-topic-link-arc-stream-v1",
                ],
                "default_representation": "varint_delta_arc_stream",
                "naive_total_bytes": b_naive_bytes,
                "varint_total_bytes": b_varint_bytes,
                "webgraph_bv_total_bytes": b_webgraph_bytes,
                "vertex_index_total_bytes": b_vertex_index_bytes,
                "after_default_representation_total_bytes": b_after_bytes,
                "after_default_pebibytes": round(b_after_bytes / (1024**5), 3),
                "vs_naive_savings_bytes": b_savings_bytes,
                "vs_naive_savings_pebibytes": round(b_savings_bytes / (1024**5), 3),
            },
            {
                "layer": "c_topic_velocity_history",
                "underlying_plan_profiles": [
                    "ache-crawl4ai-inspired-frontier-topic-velocity-recrawl-plan-v1",
                ],
                "row_bytes": topic_velocity_history_row_bytes,
                "row_count": expected_topic_site_pair_count,
                "total_bytes": c_total_bytes,
                "total_gibibytes": round(c_total_bytes / (1024**3), 3),
            },
            {
                "layer": "d_logged_bandit",
                "underlying_plan_profiles": [
                    "open-bandit-vowpal-wabbit-inspired-frontier-exploration-bandit-plan-v1",
                ],
                "bandit_window_days": bandit_window_days,
                "decision_bytes": d_decision_bytes,
                "arm_reward_bytes": d_arm_reward_bytes,
                "total_bytes": d_total_bytes,
                "total_tebibytes": round(d_total_bytes / (1024**4), 3),
            },
            {
                "layer": "e_attempt_retention_pointer",
                "underlying_plan_profiles": [
                    "scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1",
                    "frontier_attempt_retention_plan",
                ],
                "size_kind": "reported_pointer_only_no_re_computation",
                "note": (
                    "attempt retention is sized in frontier_attempt_retention_plan; "
                    "this envelope summary intentionally does not re-compute it"
                ),
            },
        ],
        "aggregate": {
            "total_bytes": aggregate_bytes,
            "total_pebibytes": round(aggregate_bytes / (1024**5), 3),
            "aggregation_kind": "sum_of_layer_totals_excluding_attempt_retention_pointer",
            "bytes_per_shard": aggregate_bytes_per_shard,
            "gibibytes_per_shard": round(aggregate_bytes_per_shard / (1024**3), 3),
        },
        "envelope_contract": {
            "raw_warc_remains_capture_side_anchor": True,
            "frontier_subsystem_storage_is_separate_from_capture_subsystem_storage": True,
            "link_graph_default_representation_is_varint_delta_arc_stream_not_webgraph_bv": True,
            "webgraph_bv_remains_cold_tier_only": True,
            "logged_bandit_layer_is_bounded_to_bandit_window_days_not_project_horizon": True,
            "attempt_retention_is_pointer_only_summary_does_not_double_count": True,
            "operator_should_review_each_underlying_plan_for_full_contract": True,
            "no_runtime_storage_decision_taken_by_this_summary": True,
        },
        "complement_with": {
            "capture_system_storage_envelope_summary": (
                "this_summary_covers_frontier_subsystem_and_must_not_be_summed_with_capture_summary_arithmetically"
            ),
            "topic_link_graph_compression_capacity_plan": "layer_b_per_representation_breakdown",
            "frontier_topic_velocity_recrawl_plan": "layer_c_velocity_band_decision_log_detail",
            "frontier_exploration_bandit_plan": "layer_d_arm_reward_schedule_and_propensity_contract",
            "frontier_attempt_retention_plan": "layer_e_attempt_retention_policy_detail",
        },
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "frontier_layer_specific_per_underlying_plan",
        },
        "limitations": [
            "summary_only",
            "no_runtime_storage_decision",
            "independent_layers_treated_additively_not_overlap_modeled",
            "layer_baselines_are_per_layer_not_shared",
            "attempt_retention_layer_is_a_pointer_only_size_not_included_in_aggregate",
            "not_replacement_for_individual_capacity_plans",
            "not_replacement_for_capture_system_storage_envelope_summary",
            "raw_urls_not_returned",
            "raw_arcs_not_returned",
            "raw_topic_text_not_returned",
            "raw_arm_definition_not_returned",
            "raw_reward_signal_not_returned",
        ],
    }


def frontier_host_priority_bucket_plan(
    *,
    expected_host_count: int,
    topic_bucket_count: int = 16,
    priority_bucket_count: int = 20,
    active_bucket_fraction: float = 0.25,
    average_bucket_row_bytes: int = 128,
    shard_count: int = 4096,
) -> dict[str, object]:
    if isinstance(expected_host_count, bool) or expected_host_count < 1:
        raise ValueError("expected_host_count must be >= 1")
    if isinstance(topic_bucket_count, bool) or topic_bucket_count < 1:
        raise ValueError("topic_bucket_count must be >= 1")
    if isinstance(priority_bucket_count, bool) or priority_bucket_count < 1:
        raise ValueError("priority_bucket_count must be >= 1")
    if isinstance(active_bucket_fraction, bool) or active_bucket_fraction <= 0 or active_bucket_fraction > 1:
        raise ValueError("active_bucket_fraction must be > 0 and <= 1")
    if isinstance(average_bucket_row_bytes, bool) or average_bucket_row_bytes < 1:
        raise ValueError("average_bucket_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    candidate_bucket_count = expected_host_count * topic_bucket_count * priority_bucket_count
    active_bucket_count = int(candidate_bucket_count * active_bucket_fraction)
    estimated_bucket_bytes = active_bucket_count * average_bucket_row_bytes
    rows_per_shard = math.ceil(active_bucket_count / shard_count)
    bytes_per_shard = rows_per_shard * average_bucket_row_bytes

    return {
        "profile": "ubicrawler-cassandra-inspired-host-priority-bucket-plan-v1",
        "source": "scheduler.url_identity.frontier_host_priority_bucket_plan",
        "bucket_model": "compact_host_topic_priority_bucket_index",
        "expected_host_count": expected_host_count,
        "topic_bucket_count": topic_bucket_count,
        "priority_bucket_count": priority_bucket_count,
        "candidate_bucket_count": candidate_bucket_count,
        "active_bucket_fraction": active_bucket_fraction,
        "estimated_active_bucket_count": active_bucket_count,
        "average_bucket_row_bytes": average_bucket_row_bytes,
        "estimated_bucket_bytes": estimated_bucket_bytes,
        "estimated_bucket_gibibytes": round(estimated_bucket_bytes / (1024**3), 3),
        "sharding": {
            "shard_count": shard_count,
            "partition_key": "host_hash_plus_topic_bucket",
            "estimated_rows_per_shard": rows_per_shard,
            "estimated_bytes_per_shard": bytes_per_shard,
            "estimated_mibibytes_per_shard": round(bytes_per_shard / (1024**2), 3),
        },
        "bucket_row_shape": {
            "keys": ["host_hash_prefix", "topic_bucket", "priority_bucket", "ready_bucket"],
            "values": [
                "estimated_url_count",
                "max_topic_score_bucket",
                "next_eligible_at_bucket",
                "host_budget_status",
            ],
            "raw_url_persisted": False,
            "raw_page_text_persisted": False,
        },
        "selection_boundaries": {
            "primary_scan": "host_topic_priority_bucket_then_ready_row_lookup",
            "host_budget_gate": "host_budget_status_checked_before_claim",
            "topic_gate": "topic_bucket_from_active_scorer_score_bucket",
            "fallback": "bounded_ready_bucket_scan_when_bucket_index_missing",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_priority_queue",
            "not_runtime_queue_scan",
            "not_host_budget_update",
            "not_frontier_claim",
            "not_crawler_execution",
            "not_worker_lease",
            "raw_urls_not_returned",
            "raw_page_text_not_returned",
        ],
    }


def frontier_host_politeness_token_bucket_plan(
    *,
    expected_active_host_count: int,
    expected_fetches_per_second: int,
    target_concurrency_per_host: float = 1.0,
    minimum_delay_ms: int = 1000,
    average_latency_ms: int = 1000,
    max_tokens_per_host: int = 4,
    average_state_row_bytes: int = 160,
    shard_count: int = 4096,
    refill_interval_seconds: int = 60,
) -> dict[str, object]:
    if isinstance(expected_active_host_count, bool) or expected_active_host_count < 1:
        raise ValueError("expected_active_host_count must be >= 1")
    if isinstance(expected_fetches_per_second, bool) or expected_fetches_per_second < 1:
        raise ValueError("expected_fetches_per_second must be >= 1")
    if isinstance(target_concurrency_per_host, bool) or target_concurrency_per_host <= 0:
        raise ValueError("target_concurrency_per_host must be > 0")
    if isinstance(minimum_delay_ms, bool) or minimum_delay_ms < 1:
        raise ValueError("minimum_delay_ms must be >= 1")
    if isinstance(average_latency_ms, bool) or average_latency_ms < 1:
        raise ValueError("average_latency_ms must be >= 1")
    if isinstance(max_tokens_per_host, bool) or max_tokens_per_host < 1:
        raise ValueError("max_tokens_per_host must be >= 1")
    if isinstance(average_state_row_bytes, bool) or average_state_row_bytes < 1:
        raise ValueError("average_state_row_bytes must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(refill_interval_seconds, bool) or refill_interval_seconds < 1:
        raise ValueError("refill_interval_seconds must be >= 1")

    latency_limited_fetches_per_host = target_concurrency_per_host * 1000 / average_latency_ms
    delay_limited_fetches_per_host = 1000 / minimum_delay_ms
    effective_fetches_per_host = min(latency_limited_fetches_per_host, delay_limited_fetches_per_host)
    required_concurrently_fetchable_hosts = math.ceil(expected_fetches_per_second / effective_fetches_per_host)
    host_state_bytes = expected_active_host_count * average_state_row_bytes
    claim_state_bytes_per_second = expected_fetches_per_second * average_state_row_bytes * 2
    periodic_refill_events_per_second = math.ceil(expected_active_host_count / refill_interval_seconds)

    return {
        "profile": "scrapy-heritrix-bubing-inspired-host-politeness-token-bucket-plan-v1",
        "source": "scheduler.url_identity.frontier_host_politeness_token_bucket_plan",
        "pacing_model": "host_slot_token_bucket_with_lazy_refill",
        "external_references": [
            "scrapy_autothrottle_download_slots",
            "heritrix_politeness_delay",
            "crawler4j_politeness_delay",
            "bubing_per_host_politeness_frontier",
            "mercator_front_back_queue_host_politeness",
        ],
        "expected_active_host_count": expected_active_host_count,
        "expected_fetches_per_second": expected_fetches_per_second,
        "target_concurrency_per_host": target_concurrency_per_host,
        "minimum_delay_ms": minimum_delay_ms,
        "average_latency_ms": average_latency_ms,
        "max_tokens_per_host": max_tokens_per_host,
        "average_state_row_bytes": average_state_row_bytes,
        "refill_interval_seconds": refill_interval_seconds,
        "estimated_latency_limited_fetches_per_host_per_second": round(latency_limited_fetches_per_host, 3),
        "estimated_delay_limited_fetches_per_host_per_second": round(delay_limited_fetches_per_host, 3),
        "estimated_effective_fetches_per_host_per_second": round(effective_fetches_per_host, 3),
        "estimated_required_concurrently_fetchable_hosts": required_concurrently_fetchable_hosts,
        "estimated_required_host_coverage_fraction": round(
            min(1.0, required_concurrently_fetchable_hosts / expected_active_host_count),
            6,
        ),
        "estimated_host_state_bytes": host_state_bytes,
        "estimated_host_state_gibibytes": round(host_state_bytes / (1024**3), 3),
        "estimated_token_debits_per_second": expected_fetches_per_second,
        "estimated_lazy_refill_evaluations_per_second": expected_fetches_per_second,
        "periodic_refill_anti_pattern": {
            "estimated_events_per_second_if_periodic": periodic_refill_events_per_second,
            "recommendation": "use_lazy_refill_on_claim_or_host_state_read",
        },
        "estimated_claim_state_bytes_per_second": claim_state_bytes_per_second,
        "estimated_claim_state_tebibytes_per_day": round(claim_state_bytes_per_second * 86_400 / (1024**4), 3),
        "per_shard": {
            "shard_count": shard_count,
            "estimated_host_state_rows": math.ceil(expected_active_host_count / shard_count),
            "estimated_fetches_per_second": math.ceil(expected_fetches_per_second / shard_count),
            "estimated_claim_state_bytes_per_second": math.ceil(claim_state_bytes_per_second / shard_count),
        },
        "state_row_shape": {
            "keys": ["host_hash_prefix", "scheme", "crawl_job_or_policy_scope"],
            "values": [
                "token_count",
                "max_tokens",
                "refill_rate_per_second",
                "last_refill_at",
                "next_available_at",
                "in_flight_count",
                "target_concurrency",
                "minimum_delay_ms",
                "rolling_latency_ms",
                "rolling_yield_score",
                "robots_crawl_delay_ms",
                "status",
            ],
            "raw_host_persisted": False,
            "raw_url_persisted": False,
        },
        "runtime_mapping": {
            "current_runtime_tables": ["host_budget_states", "apex_domains", "frontier_ready_queue"],
            "current_runtime_fields": [
                "HostBudgetState.allowed_concurrency",
                "HostBudgetState.in_flight_count",
                "HostBudgetState.cooldown_until",
                "HostBudgetState.rolling_latency_ms",
                "HostBudgetState.rolling_yield_score",
                "ApexDomain.cooldown_until",
                "TopicFrontierState.next_eligible_at",
            ],
            "future_claim_gate": "token_available_and_next_available_at_before_ready_row_claim",
        },
        "migration_sequence": [
            "keep_existing_host_budget_state_as_runtime_gate",
            "derive_lazy_token_refill_from_last_refill_at_and_minimum_delay",
            "store_compact_host_slot_state_by_hash_not_raw_url",
            "apply_token_check_before_ready_queue_claim",
            "feed_latency_yield_and_robots_delay_into_refill_rate_after_observation",
        ],
        "limitations": [
            "capacity_plan_only",
            "not_runtime_token_bucket",
            "not_autothrottle_controller",
            "not_host_budget_mutation",
            "not_ready_queue_claim_gate",
            "not_robots_fetcher",
            "not_worker_lease",
            "raw_hosts_not_returned",
            "raw_urls_not_returned",
        ],
    }


def frontier_attempt_retention_plan(
    *,
    expected_attempt_count: int,
    retention_horizon_days: int = 365,
    hot_retention_days: int = 14,
    shard_count: int = 1024,
    audit_sample_rate: float = 0.001,
) -> dict[str, object]:
    if isinstance(expected_attempt_count, bool) or expected_attempt_count < 1:
        raise ValueError("expected_attempt_count must be >= 1")
    if isinstance(retention_horizon_days, bool) or retention_horizon_days < 1:
        raise ValueError("retention_horizon_days must be >= 1")
    if isinstance(hot_retention_days, bool) or hot_retention_days < 1:
        raise ValueError("hot_retention_days must be >= 1")
    if hot_retention_days > retention_horizon_days:
        raise ValueError("hot_retention_days must be <= retention_horizon_days")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")
    if isinstance(audit_sample_rate, bool) or not 0 <= audit_sample_rate <= 1:
        raise ValueError("audit_sample_rate must be between 0 and 1")

    daily_attempt_count = math.ceil(expected_attempt_count / retention_horizon_days)
    hot_attempt_count = daily_attempt_count * hot_retention_days
    hot_attempt_row_bytes = 64
    cold_columnar_row_bytes = 24
    hot_attempt_bytes = hot_attempt_count * hot_attempt_row_bytes
    cold_export_bytes = expected_attempt_count * cold_columnar_row_bytes
    per_shard_hot_attempt_count = math.ceil(hot_attempt_count / shard_count)
    retained_audit_event_count = math.ceil(expected_attempt_count * audit_sample_rate)
    hot_attempt_time_window_days = 1
    active_hot_attempt_time_windows = math.ceil(hot_retention_days / hot_attempt_time_window_days)
    attempts_per_time_window = daily_attempt_count * hot_attempt_time_window_days
    attempts_per_time_window_per_shard = math.ceil(attempts_per_time_window / shard_count)
    timescale_chunk_interval_days = 1
    timescale_compression_after_days = min(7, hot_retention_days)
    timescale_compressed_chunk_count = max(0, hot_retention_days - timescale_compression_after_days)
    timescale_uncompressed_chunk_count = min(hot_retention_days, timescale_compression_after_days)
    timescale_compression_ratio = 10
    timescale_compressed_row_bytes = math.ceil(hot_attempt_row_bytes / timescale_compression_ratio)
    timescale_estimated_hot_bytes = (
        timescale_uncompressed_chunk_count * daily_attempt_count * hot_attempt_row_bytes
        + timescale_compressed_chunk_count * daily_attempt_count * timescale_compressed_row_bytes
    )

    return {
        "profile": "parquet-iceberg-inspired-frontier-attempt-retention-plan-v1",
        "source": "scheduler.url_identity.frontier_attempt_retention_plan",
        "retention_model": "hot_attempt_rows_plus_columnar_cold_exports",
        "expected_attempt_count": expected_attempt_count,
        "retention_horizon_days": retention_horizon_days,
        "daily_attempt_count": daily_attempt_count,
        "hot_retention_days": hot_retention_days,
        "shard_count": shard_count,
        "hot_attempt_rows": {
            "retained_attempt_count": hot_attempt_count,
            "estimated_row_bytes": hot_attempt_row_bytes,
            "estimated_bytes": hot_attempt_bytes,
            "tebibytes": round(hot_attempt_bytes / (1024**4), 3),
            "per_shard": {
                "retained_attempt_count": per_shard_hot_attempt_count,
                "estimated_bytes": per_shard_hot_attempt_count * hot_attempt_row_bytes,
                "gibibytes": round((per_shard_hot_attempt_count * hot_attempt_row_bytes) / (1024**3), 3),
            },
        },
        "cold_columnar_exports": {
            "formats": ["Apache Parquet", "Apache Iceberg table"],
            "partition_spec": ["attempt_day", "shard_id"],
            "estimated_columnar_row_bytes": cold_columnar_row_bytes,
            "estimated_bytes": cold_export_bytes,
            "tebibytes": round(cold_export_bytes / (1024**4), 3),
            "target_file_size_mib": 512,
            "suggested_columns": [
                "attempt_id",
                "url_id",
                "attempt_day",
                "shard_id",
                "status",
                "duration_ms",
                "capture_kind",
                "capture_id",
                "evidence_pointer",
            ],
        },
        "hot_attempt_compaction": {
            "profile": "scylladb-cassandra-inspired-hot-attempt-compaction-policy-v1",
            "storage_hint": "time_window_compaction_with_ttl",
            "time_window_days": hot_attempt_time_window_days,
            "ttl_days": hot_retention_days,
            "estimated_active_time_windows": active_hot_attempt_time_windows,
            "estimated_attempts_per_time_window": attempts_per_time_window,
            "estimated_attempts_per_time_window_per_shard": attempts_per_time_window_per_shard,
            "partition_key": ["attempt_day", "shard_id"],
            "clustering_columns": ["attempted_at", "attempt_id"],
            "compaction_goal": "drop_expired_time_windows_without_row_by_row_delete",
        },
        "timescaledb_hot_store": {
            "profile": "timescaledb-inspired-frontier-attempt-hot-store-plan-v1",
            "storage_hint": "hypertable_with_compressed_chunks",
            "hypertable": {
                "table": "frontier_attempts",
                "time_column": "created_at",
                "chunk_time_interval_days": timescale_chunk_interval_days,
                "estimated_active_chunk_count": active_hot_attempt_time_windows,
                "estimated_attempts_per_chunk": daily_attempt_count,
            },
            "compression_policy": {
                "compress_after_days": timescale_compression_after_days,
                "estimated_uncompressed_chunk_count": timescale_uncompressed_chunk_count,
                "estimated_compressed_chunk_count": timescale_compressed_chunk_count,
                "assumed_compression_ratio": f"{timescale_compression_ratio}:1",
                "estimated_compressed_row_bytes": timescale_compressed_row_bytes,
            },
            "retention_policy": {
                "drop_after_days": hot_retention_days,
                "retention_boundary": "hot_attempt_rows_only",
            },
            "reorder_policy": {
                "index_hint": ["apex_domain_id", "created_at DESC"],
                "goal": "host_recent_attempts_sequential_read",
            },
            "estimated_hot_store_bytes_after_compression": timescale_estimated_hot_bytes,
            "estimated_hot_store_tebibytes_after_compression": round(timescale_estimated_hot_bytes / (1024**4), 3),
            "extension_required": "timescaledb",
            "extension_installed_by_plan": False,
        },
        "continuous_aggregate_plan": {
            "profile": "timescaledb-inspired-frontier-attempt-continuous-aggregate-plan-v1",
            "materialized_views": [
                {
                    "name": "host_attempt_hourly_v1",
                    "bucket": "1 hour",
                    "group_by": ["hour", "apex_domain_id"],
                    "metrics": ["attempt_count", "success_count", "failure_count", "mean_duration_ms"],
                },
                {
                    "name": "topic_label_daily_v1",
                    "bucket": "1 day",
                    "group_by": ["day", "topic_label"],
                    "metrics": ["attempt_count", "topic_hit_count", "saved_information_hit_count"],
                },
                {
                    "name": "scorer_version_daily_kpi_v1",
                    "bucket": "1 day",
                    "group_by": ["day", "scorer_version"],
                    "metrics": ["attempt_count", "topic_hit_rate", "capture_success_rate"],
                },
            ],
            "scorecard_query_model": "read_hourly_or_daily_buckets_instead_of_attempt_rows",
            "real_time_aggregate": True,
        },
        "audit_sampling": {
            "sample_rate": audit_sample_rate,
            "retained_audit_event_count": retained_audit_event_count,
            "raw_decision_snapshot_default": "bounded_sample_only",
        },
        "limitations": [
            "capacity_plan_only",
            "not_runtime_export_job",
            "not_runtime_compaction_policy",
            "not_timescaledb_extension_install",
            "not_hypertable_migration",
            "not_continuous_aggregate_creation",
            "not_retention_enforcement",
            "not_legal_hold_policy",
            "not_lossless_raw_audit_store",
        ],
    }


def frontier_state_log_compaction_plan(
    *,
    expected_frontier_url_count: int,
    expected_state_update_count: int,
    uncompacted_head_fraction: float = 0.02,
    tombstone_fraction: float = 0.05,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_frontier_url_count, bool) or expected_frontier_url_count < 1:
        raise ValueError("expected_frontier_url_count must be >= 1")
    if isinstance(expected_state_update_count, bool) or expected_state_update_count < 1:
        raise ValueError("expected_state_update_count must be >= 1")
    if isinstance(uncompacted_head_fraction, bool) or not 0 < uncompacted_head_fraction < 1:
        raise ValueError("uncompacted_head_fraction must be greater than 0 and less than 1")
    if isinstance(tombstone_fraction, bool) or not 0 <= tombstone_fraction < 1:
        raise ValueError("tombstone_fraction must be greater than or equal to 0 and less than 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    latest_state_row_bytes = 96
    update_record_bytes = 64
    tombstone_record_bytes = 32
    latest_state_bytes = expected_frontier_url_count * latest_state_row_bytes
    retained_update_count = math.ceil(expected_state_update_count * uncompacted_head_fraction)
    uncompacted_head_bytes = retained_update_count * update_record_bytes
    tombstone_count = math.ceil(expected_frontier_url_count * tombstone_fraction)
    tombstone_bytes = tombstone_count * tombstone_record_bytes
    per_shard_frontier_url_count = math.ceil(expected_frontier_url_count / shard_count)
    per_shard_retained_update_count = math.ceil(retained_update_count / shard_count)

    return {
        "profile": "kafka-inspired-frontier-state-log-compaction-plan-v1",
        "source": "scheduler.url_identity.frontier_state_log_compaction_plan",
        "state_model": "keyed_compacted_latest_frontier_state_plus_uncompacted_update_head",
        "expected_frontier_url_count": expected_frontier_url_count,
        "expected_state_update_count": expected_state_update_count,
        "shard_count": shard_count,
        "latest_state_snapshot": {
            "key_shape": ["url_id"],
            "value_columns": [
                "crawl_status",
                "priority_score",
                "topic_score",
                "uncertainty_score",
                "next_eligible_at_ms",
                "state_flags16",
                "evidence_pointer64",
            ],
            "estimated_row_bytes": latest_state_row_bytes,
            "estimated_bytes": latest_state_bytes,
            "gibibytes": round(latest_state_bytes / (1024**3), 3),
        },
        "uncompacted_update_head": {
            "fraction_of_total_updates": uncompacted_head_fraction,
            "retained_update_count": retained_update_count,
            "estimated_record_bytes": update_record_bytes,
            "estimated_bytes": uncompacted_head_bytes,
            "gibibytes": round(uncompacted_head_bytes / (1024**3), 3),
        },
        "tombstones": {
            "fraction_of_frontier_urls": tombstone_fraction,
            "estimated_tombstone_count": tombstone_count,
            "estimated_record_bytes": tombstone_record_bytes,
            "estimated_bytes": tombstone_bytes,
            "gibibytes": round(tombstone_bytes / (1024**3), 3),
            "delete_marker_shape": ["url_id", "null_state_payload"],
        },
        "partitioning": {
            "partition_key": "url_id_hash",
            "per_shard_frontier_url_count": per_shard_frontier_url_count,
            "per_shard_retained_update_count": per_shard_retained_update_count,
        },
        "compaction_policy": {
            "cleanup_policy": "compact",
            "key_fields": ["url_id"],
            "uncompacted_head_retained": True,
            "tombstone_delete_markers": True,
        },
        "raw_url_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_log",
            "not_exactly_once_guarantee",
            "not_attempt_history_store",
            "not_raw_url_store",
        ],
    }


def frontier_checkpoint_recovery_plan(
    *,
    expected_frontier_url_count: int,
    expected_state_update_rate_per_second: int,
    checkpoint_interval_seconds: int = 60,
    recovery_replay_seconds: int = 300,
    shard_count: int = 1024,
) -> dict[str, object]:
    if isinstance(expected_frontier_url_count, bool) or expected_frontier_url_count < 1:
        raise ValueError("expected_frontier_url_count must be >= 1")
    if (
        isinstance(expected_state_update_rate_per_second, bool)
        or expected_state_update_rate_per_second < 1
    ):
        raise ValueError("expected_state_update_rate_per_second must be >= 1")
    if isinstance(checkpoint_interval_seconds, bool) or checkpoint_interval_seconds < 1:
        raise ValueError("checkpoint_interval_seconds must be >= 1")
    if isinstance(recovery_replay_seconds, bool) or recovery_replay_seconds < 1:
        raise ValueError("recovery_replay_seconds must be >= 1")
    if isinstance(shard_count, bool) or shard_count < 1:
        raise ValueError("shard_count must be >= 1")

    checkpoint_row_bytes = 96
    update_record_bytes = 64
    checkpoint_bytes = expected_frontier_url_count * checkpoint_row_bytes
    per_shard_frontier_url_count = math.ceil(expected_frontier_url_count / shard_count)
    update_count_per_checkpoint = expected_state_update_rate_per_second * checkpoint_interval_seconds
    checkpoint_delta_bytes = update_count_per_checkpoint * update_record_bytes
    recovery_update_count = expected_state_update_rate_per_second * recovery_replay_seconds
    recovery_replay_bytes = recovery_update_count * update_record_bytes
    per_shard_recovery_update_count = math.ceil(recovery_update_count / shard_count)

    return {
        "profile": "flink-kafka-inspired-frontier-checkpoint-recovery-plan-v1",
        "source": "scheduler.url_identity.frontier_checkpoint_recovery_plan",
        "recovery_model": "periodic_checkpoint_plus_bounded_replay_tail",
        "expected_frontier_url_count": expected_frontier_url_count,
        "expected_state_update_rate_per_second": expected_state_update_rate_per_second,
        "checkpoint_interval_seconds": checkpoint_interval_seconds,
        "recovery_replay_seconds": recovery_replay_seconds,
        "shard_count": shard_count,
        "checkpoint_snapshot": {
            "state_key": ["url_id"],
            "estimated_row_bytes": checkpoint_row_bytes,
            "estimated_bytes": checkpoint_bytes,
            "gibibytes": round(checkpoint_bytes / (1024**3), 3),
            "per_shard": {
                "frontier_url_count": per_shard_frontier_url_count,
                "estimated_bytes": per_shard_frontier_url_count * checkpoint_row_bytes,
                "gibibytes": round((per_shard_frontier_url_count * checkpoint_row_bytes) / (1024**3), 6),
            },
        },
        "checkpoint_delta": {
            "update_count_per_checkpoint": update_count_per_checkpoint,
            "estimated_record_bytes": update_record_bytes,
            "estimated_bytes_per_checkpoint": checkpoint_delta_bytes,
            "gibibytes_per_checkpoint": round(checkpoint_delta_bytes / (1024**3), 3),
        },
        "recovery_replay_tail": {
            "update_count": recovery_update_count,
            "estimated_record_bytes": update_record_bytes,
            "estimated_bytes": recovery_replay_bytes,
            "gibibytes": round(recovery_replay_bytes / (1024**3), 3),
            "per_shard": {
                "update_count": per_shard_recovery_update_count,
                "estimated_bytes": per_shard_recovery_update_count * update_record_bytes,
                "gibibytes": round((per_shard_recovery_update_count * update_record_bytes) / (1024**3), 6),
            },
        },
        "checkpoint_policy": {
            "checkpoint_trigger": "periodic",
            "checkpoint_contents": ["latest_frontier_state_snapshot", "source_offsets_or_update_sequence"],
            "restore_path": ["load_latest_completed_checkpoint", "replay_state_updates_after_checkpoint"],
            "replay_tail_bound": "recovery_replay_seconds",
        },
        "raw_url_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_checkpoint",
            "not_worker_lease",
            "not_exactly_once_guarantee",
            "not_failure_detector",
            "not_raw_url_store",
        ],
    }


def _is_default_port(scheme: str, port: int) -> bool:
    return (scheme == "http" and port == 80) or (scheme == "https" and port == 443)


def _surt_host_key(hostname: str) -> str:
    labels = []
    for label in hostname.strip(".").split("."):
        if not label:
            continue
        labels.append(_idna_label(label))
    return ",".join(reversed(labels))


def _idna_label(label: str) -> str:
    try:
        return label.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return label.lower()


def _is_surt_tracking_query_key(key: str) -> bool:
    normalized = key.strip().lower()
    return normalized.startswith("utm_") or normalized in _SURT_TRACKING_QUERY_KEYS
