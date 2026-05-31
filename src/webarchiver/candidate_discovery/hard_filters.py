from __future__ import annotations

from collections import Counter
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from webarchiver.candidate_discovery.config import UrlFilterPolicy
from webarchiver.candidate_discovery.types import UrlCandidate


_SOFT_REJECT_REASONS = {"nofollow-soft", "tracking-only-variant"}


def apply_hard_filters(candidate: UrlCandidate, policy: UrlFilterPolicy) -> UrlCandidate:
    normalized, reason = normalize_url(candidate.url, policy)
    candidate.url = normalized or candidate.url
    candidate.canonical_key = normalized
    if reason is not None:
        candidate.decision = "soft_rejected" if reason in _SOFT_REJECT_REASONS else "hard_rejected"
        candidate.reject_reason = reason
        return candidate
    parts = urlsplit(candidate.url)
    path = (parts.path or "/").lower()
    query = parse_qs(parts.query, keep_blank_values=True)
    reason = _reject_reason(path, parts.query, query, candidate, policy)
    if reason is not None:
        candidate.decision = "soft_rejected" if reason in _SOFT_REJECT_REASONS else "hard_rejected"
        candidate.reject_reason = reason
    return candidate


def normalize_url(url: str, policy: UrlFilterPolicy) -> tuple[str | None, str | None]:
    candidate = str(url or "").strip()
    if not candidate:
        return None, "empty-url"
    if len(candidate) > policy.max_url_length:
        return None, "url-too-long"
    parts = urlsplit(candidate)
    if parts.fragment and not parts.path and not parts.query:
        return None, "fragment-only"
    scheme = parts.scheme.lower()
    if scheme not in policy.allowed_schemes:
        return None, "non-http-url"
    if parts.fragment:
        parts = parts._replace(fragment="")
    host = (parts.hostname or "").lower()
    if not host:
        return None, "missing-host"
    netloc = host
    if parts.port is not None and not _is_default_port(scheme, parts.port):
        netloc = f"{host}:{parts.port}"
    query_pairs = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in policy.tracking_query_keys
    ]
    session_present = any(key.lower() in policy.session_query_keys for key, _value in query_pairs)
    query_pairs = [(key, value) for key, value in query_pairs if key.lower() not in policy.session_query_keys]
    query = urlencode(sorted(query_pairs), doseq=True)
    normalized = urlunsplit((scheme, netloc, parts.path or "/", query, ""))
    if session_present:
        return normalized, "tracking-only-variant"
    return normalized, None


def _reject_reason(
    path: str,
    raw_query: str,
    query: dict[str, list[str]],
    candidate: UrlCandidate,
    policy: UrlFilterPolicy,
) -> str | None:
    if path.endswith(policy.asset_suffixes):
        return "non-html-asset"
    if any(token in path for token in policy.auth_path_tokens):
        return "auth-or-account"
    if any(token in path for token in policy.utility_path_tokens):
        return "utility-url"
    if any(token in path for token in policy.trap_path_tokens):
        return "path-trap"
    if len(raw_query) > policy.max_query_length:
        return "query-trap"
    if any(key.lower() in policy.search_query_keys for key in query):
        return "search-results"
    if _looks_like_query_trap(query, policy):
        return "query-trap"
    if _has_repeated_path_segment(path, policy.max_repeated_path_segment):
        return "path-repetition"
    if str(candidate.rel or "").lower() == "nofollow":
        return "nofollow-soft"
    return None


def _is_default_port(scheme: str, port: int) -> bool:
    return (scheme == "http" and port == 80) or (scheme == "https" and port == 443)


def _looks_like_query_trap(query: dict[str, list[str]], policy: UrlFilterPolicy) -> bool:
    if not query:
        return False
    total_values = sum(len(values) for values in query.values())
    if total_values >= policy.query_trap_total_value_threshold:
        return True
    return any(len(values) >= policy.query_trap_repeated_value_threshold for values in query.values())


def _has_repeated_path_segment(path: str, limit: int) -> bool:
    segments = [segment for segment in path.split("/") if segment]
    if not segments:
        return False
    counts = Counter(segments)
    return any(count > limit for count in counts.values())
