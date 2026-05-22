from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable
from urllib.parse import parse_qs, urlparse

from webarchiver.db.enums import PageType
from webarchiver.parsing.page_classifier import classify_page

_TRANSIENT_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}
_TERMINAL_HTTP_STATUSES = {400, 401, 403, 404, 405, 410, 451}
TRIAL_QUOTA_BLOCKED_ERROR_KIND = "blocked_trial_quota"
_TRIAL_QUOTA_BLOCKED_ERROR_PREFIX = f"{TRIAL_QUOTA_BLOCKED_ERROR_KIND}:"
_SEARCH_QUERY_KEYS = {"q", "query", "search", "s", "term"}
_PAGINATION_QUERY_KEYS = {"page", "p", "offset"}
_QUERY_TRAP_TOTAL_VALUE_THRESHOLD = 8
_QUERY_TRAP_REPEATED_VALUE_THRESHOLD = 4
_AUTH_TOKENS = ("/login", "/logout", "/signin", "/signup", "/account", "/auth", "/session")
_UTILITY_TOKENS = ("/feed", "/rss", "/api/", "/xmlrpc", "/wp-admin")
_RENDER_HINT_TOKENS = ("/app", "/viewer", "/embed", "/spa", "/client")
_ASSET_SUFFIXES = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".pdf",
    ".zip",
    ".css",
    ".js",
    ".json",
    ".xml",
)


@dataclass(frozen=True, slots=True)
class LatestUrlState:
    last_attempted_at: datetime | None = None
    last_success_at: datetime | None = None
    last_capture_id: int | None = None
    last_http_status: int | None = None
    last_error_kind: str | None = None
    consecutive_failures: int = 0


@dataclass(frozen=True, slots=True)
class PathHeuristicHints:
    path_class: str
    priority_hint: int
    revisit_hint: str
    suppression_hint: str | None
    should_render_hint: bool
    reason_tags: tuple[str, ...]


StrategyHook = Callable[[str, LatestUrlState, PathHeuristicHints], PathHeuristicHints | None]


__all__ = [
    "LatestUrlState",
    "PathHeuristicHints",
    "TRIAL_QUOTA_BLOCKED_ERROR_KIND",
    "evaluate_path_heuristics",
    "is_new_candidate",
    "is_retry_candidate",
    "is_revisit_candidate",
    "is_trial_quota_blocked_candidate",
    "trial_quota_blocked_error_kind",
]


def trial_quota_blocked_error_kind(blocked_url_id: int) -> str:
    return f"{_TRIAL_QUOTA_BLOCKED_ERROR_PREFIX}{blocked_url_id}"


def is_trial_quota_blocked_candidate(latest_state: LatestUrlState | None) -> bool:
    state = latest_state or LatestUrlState()
    return state.last_error_kind == TRIAL_QUOTA_BLOCKED_ERROR_KIND or (
        state.last_error_kind is not None and state.last_error_kind.startswith(_TRIAL_QUOTA_BLOCKED_ERROR_PREFIX)
    )


def is_new_candidate(latest_state: LatestUrlState | None) -> bool:
    state = latest_state or LatestUrlState()
    return (
        state.last_attempted_at is None
        and state.last_success_at is None
        and state.last_capture_id is None
        and state.last_http_status is None
        and state.last_error_kind is None
        and state.consecutive_failures == 0
    )


def is_retry_candidate(latest_state: LatestUrlState | None) -> bool:
    state = latest_state or LatestUrlState()
    if is_new_candidate(state):
        return False
    if is_trial_quota_blocked_candidate(state):
        return False
    if _is_terminal_http_status(state.last_http_status):
        return False
    return (
        state.consecutive_failures > 0
        or state.last_error_kind is not None
        or state.last_http_status in _TRANSIENT_HTTP_STATUSES
    )


def is_revisit_candidate(latest_state: LatestUrlState | None) -> bool:
    state = latest_state or LatestUrlState()
    if is_new_candidate(state) or is_retry_candidate(state):
        return False
    if is_trial_quota_blocked_candidate(state):
        return False
    if _is_terminal_http_status(state.last_http_status):
        return False
    return state.last_success_at is not None or state.last_capture_id is not None


def evaluate_path_heuristics(
    url: str,
    *,
    latest_state: LatestUrlState | None = None,
    strategy_hook: StrategyHook | None = None,
) -> PathHeuristicHints:
    state = latest_state or LatestUrlState()
    parsed = urlparse(url)
    path = (parsed.path or "/").lower()
    query = parse_qs(parsed.query, keep_blank_values=True)

    path_class, priority_hint, revisit_hint, should_render_hint, reasons = _classify_path(url, path, query)
    suppression_hint: str | None = _default_suppression_for_path_class(path_class)

    if _has_pagination(path, query):
        _append_reason(reasons, "pagination")
        priority_hint -= 10

    if _has_search_query(query):
        _append_reason(reasons, "query-search")

    if is_trial_quota_blocked_candidate(state):
        suppression_hint = "trial-quota-blocked"
        revisit_hint = "rare"
        should_render_hint = False
        priority_hint = min(priority_hint, -80)
        _append_reason(reasons, "trial-quota-blocked")
    elif is_new_candidate(state):
        _append_reason(reasons, "new-candidate")
        priority_hint += 15
    elif is_retry_candidate(state):
        _append_reason(reasons, "retry-candidate")
        priority_hint -= min(20 + state.consecutive_failures * 10, 60)
        if state.consecutive_failures >= 2 or state.last_http_status in _TRANSIENT_HTTP_STATUSES:
            suppression_hint = "failure-backoff"
            _append_reason(reasons, "failure-backoff")
            priority_hint = min(priority_hint, -10)
    elif is_revisit_candidate(state):
        _append_reason(reasons, "revisit-candidate")
        priority_hint += 5

    if _is_terminal_http_status(state.last_http_status):
        suppression_hint = "terminal-http"
        revisit_hint = "rare"
        priority_hint = min(priority_hint, -80)
        _append_reason(reasons, "terminal-http")

    if should_render_hint and suppression_hint is not None:
        should_render_hint = False

    hints = PathHeuristicHints(
        path_class=path_class,
        priority_hint=priority_hint,
        revisit_hint=revisit_hint,
        suppression_hint=suppression_hint,
        should_render_hint=should_render_hint,
        reason_tags=tuple(reasons),
    )
    return _apply_strategy_hook(url, state, hints, strategy_hook)


def _classify_path(url: str, path: str, query: dict[str, list[str]]) -> tuple[str, int, str, bool, list[str]]:
    if path.endswith(_ASSET_SUFFIXES):
        return "asset", -40, "rare", False, ["asset"]
    if any(token in path for token in _AUTH_TOKENS):
        return "auth", -70, "rare", False, ["auth"]
    if any(token in path for token in _UTILITY_TOKENS):
        return "utility", -35, "rare", False, ["utility"]
    if _has_search_query(query):
        reasons = ["search"]
        return "search", -40, "rare", False, reasons
    if _looks_like_query_trap(query):
        return "query_trap", -80, "rare", False, ["query-trap"]

    page_type = classify_page(url)
    if page_type is PageType.HOME:
        return "root", 35, "rapid", _looks_dynamic(path, query), ["root"]
    if page_type is PageType.THREAD:
        return "content", 70, "normal", _looks_dynamic(path, query), ["content", "thread"]
    if page_type is PageType.ARTICLE:
        return "content", 65, "normal", _looks_dynamic(path, query), ["content", "article"]
    if page_type is PageType.LISTING:
        return "listing", 40, "rapid", _looks_dynamic(path, query), ["listing"]
    if page_type is PageType.TAG:
        return "listing", 25, "slow", False, ["listing", "tag"]
    if page_type is PageType.AUTHOR:
        return "listing", 20, "slow", False, ["listing", "author"]
    if page_type is PageType.ARCHIVE:
        return "archive", 15, "slow", False, ["archive"]
    if page_type is PageType.SEARCH:
        return "search", -40, "rare", False, ["search"]
    return "other", 5, "slow", _looks_dynamic(path, query), ["other"]


def _default_suppression_for_path_class(path_class: str) -> str | None:
    if path_class == "search":
        return "search-results"
    if path_class == "query_trap":
        return "query-trap"
    if path_class == "auth":
        return "auth-required"
    if path_class == "asset":
        return "non-html-asset"
    return None


def _looks_dynamic(path: str, query: dict[str, list[str]]) -> bool:
    if any(token in path for token in _RENDER_HINT_TOKENS):
        return True
    return any(key.lower() in {"view", "tab", "mode"} for key in query)


def _has_search_query(query: dict[str, list[str]]) -> bool:
    return any(key.lower() in _SEARCH_QUERY_KEYS for key in query)


def _has_pagination(path: str, query: dict[str, list[str]]) -> bool:
    if "/page/" in path:
        return True
    return any(key.lower() in _PAGINATION_QUERY_KEYS for key in query)


def _looks_like_query_trap(query: dict[str, list[str]]) -> bool:
    if not query:
        return False
    total_values = sum(len(values) for values in query.values())
    if total_values >= _QUERY_TRAP_TOTAL_VALUE_THRESHOLD:
        return True
    return any(len(values) >= _QUERY_TRAP_REPEATED_VALUE_THRESHOLD for values in query.values())


def _is_terminal_http_status(status_code: int | None) -> bool:
    return status_code in _TERMINAL_HTTP_STATUSES


def _append_reason(reasons: list[str], reason: str) -> None:
    if reason not in reasons:
        reasons.append(reason)


def _apply_strategy_hook(
    url: str,
    latest_state: LatestUrlState,
    hints: PathHeuristicHints,
    strategy_hook: StrategyHook | None,
) -> PathHeuristicHints:
    if strategy_hook is None:
        return hints
    adjusted = strategy_hook(url, latest_state, hints)
    return adjusted or hints
