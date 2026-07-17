from __future__ import annotations

import hashlib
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
    treated as distinct registered domains for scheduling and storage. When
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
        "not_runtime_scheduling_mutation",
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
        "frontier_grouping_contract": "frontier_grouping_uses_apex_domain",
        "sample_limit": sample_limit,
        "sample_profiles": sample_profiles,
        "limitations": limitations,
    }


def canonical_frontier_key(url: str) -> str:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    hostname = (parts.hostname or "").lower()
    port = parts.port
    netloc = f"[{hostname}]" if ":" in hostname else hostname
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
