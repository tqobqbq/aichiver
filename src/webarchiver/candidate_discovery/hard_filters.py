from __future__ import annotations

import re
from collections import Counter
from ipaddress import ip_address
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from webarchiver.candidate_discovery.config import UrlFilterPolicy
from webarchiver.candidate_discovery.types import UrlCandidate


_MALFORMED_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
_LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal")


def apply_hard_filters(candidate: UrlCandidate, policy: UrlFilterPolicy) -> UrlCandidate:
    """Normalize the candidate URL, hard-reject the unfetchable, record soft penalties."""
    normalized, reason = normalize_url(candidate.url, policy)
    candidate.url = normalized or candidate.url
    candidate.canonical_key = normalized
    if reason is None:
        parts = urlsplit(candidate.url)
        path = (parts.path or "/").lower()
        query = parse_qs(parts.query, keep_blank_values=True)
        reason = _hard_reject_reason(path, parts.query, query, policy)
        candidate.penalty_reasons = _penalty_reasons(path, parts.query, query, candidate, policy)
    if reason is not None:
        candidate.decision = "hard_rejected"
        candidate.reject_reason = reason
    return candidate


def is_asset_url(url: str, policy: UrlFilterPolicy) -> bool:
    """Suffix heuristic, computed on the fly and never persisted."""
    return (urlsplit(url).path or "").lower().endswith(policy.asset_suffixes)


def normalize_url(url: str, policy: UrlFilterPolicy) -> tuple[str | None, str | None]:
    candidate = str(url or "").strip()
    if not candidate:
        return None, "empty-url"
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in candidate):
        return None, "control-characters"
    if len(candidate) > policy.max_url_length:
        return None, "url-too-long"
    if _MALFORMED_PERCENT.search(candidate):
        return None, "malformed-percent-encoding"
    try:
        parts = urlsplit(candidate)
        port = parts.port
    except ValueError:
        return None, "malformed-url"
    if parts.fragment and not parts.netloc and not parts.path and not parts.query:
        return None, "fragment-only"
    scheme = parts.scheme.lower()
    if scheme not in policy.allowed_schemes:
        return None, "non-http-url"
    if parts.username is not None or parts.password is not None:
        return None, "credentials-in-url"
    host = (parts.hostname or "").lower()
    if not host:
        return None, "missing-host"
    if _is_local_host(host):
        return None, "local-address"
    netloc = host if port is None or _is_default_port(scheme, port) else f"{host}:{port}"
    dropped_keys = policy.tracking_query_keys | policy.session_query_keys
    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in dropped_keys
    ]
    query = urlencode(sorted(query_pairs), doseq=True)
    return urlunsplit((scheme, netloc, parts.path or "/", query, "")), None


def _hard_reject_reason(
    path: str,
    raw_query: str,
    query: dict[str, list[str]],
    policy: UrlFilterPolicy,
) -> str | None:
    if any(token in path for token in policy.auth_path_tokens):
        return "auth-or-account"
    if any(token in path for token in policy.utility_path_tokens):
        return "utility-url"
    if any(token in path for token in policy.trap_path_tokens):
        return "path-trap"
    if len(raw_query) > policy.max_query_length:
        return "query-trap"
    if _looks_like_query_trap(query, policy):
        return "query-trap"
    if _max_repeated_path_segment(path) > policy.max_repeated_path_segment:
        return "path-repetition"
    return None


def _penalty_reasons(
    path: str,
    raw_query: str,
    query: dict[str, list[str]],
    candidate: UrlCandidate,
    policy: UrlFilterPolicy,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if any(key.lower() in policy.search_query_keys for key in query):
        reasons.append("search-results")
    if str(candidate.rel or "").lower() == "nofollow":
        reasons.append("nofollow")
    total_values = sum(len(values) for values in query.values())
    if len(raw_query) > policy.max_query_length // 2 or total_values >= max(2, policy.query_trap_total_value_threshold // 2):
        reasons.append("query-heavy")
    if _max_repeated_path_segment(path) == policy.max_repeated_path_segment:
        reasons.append("repeated-path")
    return tuple(reasons)


def _is_local_host(host: str) -> bool:
    name = host.strip("[]")
    try:
        return not ip_address(name).is_global
    except ValueError:
        return name == "localhost" or name.endswith(_LOCAL_HOST_SUFFIXES)


def _is_default_port(scheme: str, port: int) -> bool:
    return (scheme == "http" and port == 80) or (scheme == "https" and port == 443)


def _looks_like_query_trap(query: dict[str, list[str]], policy: UrlFilterPolicy) -> bool:
    if not query:
        return False
    total_values = sum(len(values) for values in query.values())
    if total_values >= policy.query_trap_total_value_threshold:
        return True
    return any(len(values) >= policy.query_trap_repeated_value_threshold for values in query.values())


def _max_repeated_path_segment(path: str) -> int:
    segments = [segment for segment in path.split("/") if segment]
    return max(Counter(segments).values(), default=0)
