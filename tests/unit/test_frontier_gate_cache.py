"""Apex resolution cache: TTL, trial bucketing, plain-value entries (design §7)."""

from __future__ import annotations

from types import SimpleNamespace

from webarchiver.candidate_discovery import frontier_gate
from webarchiver.candidate_discovery.frontier_gate import (
    apex_domain_id,
    apex_resolution_cache_info,
    clear_apex_resolution_cache,
    eligible_for_frontier,
)


class _CountingContext:
    def __init__(self, status: str = "active") -> None:
        self.status = status
        self.calls = 0

    def get_or_create_apex_domain(self, url: str):
        self.calls += 1
        return SimpleNamespace(id=7, status=self.status)


def test_resolution_is_cached_within_ttl() -> None:
    ctx = _CountingContext()
    assert eligible_for_frontier(ctx, "https://example.com/a") is True
    assert apex_domain_id(ctx, "https://example.com/b") == 7
    assert eligible_for_frontier(ctx, "https://sub.example.com/c") is True  # same apex
    assert ctx.calls == 1

    info = apex_resolution_cache_info()
    assert info["profile"] == "webarchiver-apex-resolution-cache-v1"
    assert info["cached_entries"] == 1


def test_status_change_becomes_visible_after_ttl(monkeypatch) -> None:
    ctx = _CountingContext()
    clock = {"now": 1000.0}
    monkeypatch.setattr(frontier_gate, "_now", lambda: clock["now"])

    assert eligible_for_frontier(ctx, "https://example.com/") is True
    ctx.status = "banned"
    assert eligible_for_frontier(ctx, "https://example.com/") is True  # stale within TTL
    clock["now"] += frontier_gate._TTL_SECONDS + 1
    assert eligible_for_frontier(ctx, "https://example.com/") is False
    assert ctx.calls == 2


def test_banned_and_paused_are_ineligible_but_id_still_resolves() -> None:
    for status in ("banned", "paused"):
        clear_apex_resolution_cache()
        ctx = _CountingContext(status=status)
        assert eligible_for_frontier(ctx, "https://example.com/") is False
        assert apex_domain_id(ctx, "https://example.com/") == 7
        assert ctx.calls == 1  # second call served from cache


def test_unresolvable_context_fails_open_and_is_not_cached() -> None:
    assert eligible_for_frontier(object(), "https://example.com/") is True
    assert apex_domain_id(object(), "https://example.com/") is None
    assert apex_resolution_cache_info()["cached_entries"] == 0

    class Exploding:
        def get_or_create_apex_domain(self, url: str):
            raise RuntimeError("db down")

    assert eligible_for_frontier(Exploding(), "https://example.com/") is True
    assert apex_resolution_cache_info()["cached_entries"] == 0


def test_invalid_url_is_ineligible_without_touching_context() -> None:
    ctx = _CountingContext()
    assert eligible_for_frontier(ctx, "not a url") is False
    assert apex_domain_id(ctx, "not a url") is None
    assert ctx.calls == 0


def test_clear_resets_entries() -> None:
    ctx = _CountingContext()
    eligible_for_frontier(ctx, "https://example.com/")
    clear_apex_resolution_cache()
    assert apex_resolution_cache_info()["cached_entries"] == 0
    eligible_for_frontier(ctx, "https://example.com/")
    assert ctx.calls == 2
