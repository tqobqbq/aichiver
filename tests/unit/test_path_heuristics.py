from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from webarchiver.application.frontier_projection_policy import projected_status
from webarchiver.db.enums import PageType
import webarchiver.scheduler.path_heuristics as path_heuristics
from webarchiver.scheduler.path_heuristics import (
    LatestUrlState,
    PathHeuristicHints,
    evaluate_path_heuristics,
    is_new_candidate,
    is_retry_candidate,
    is_revisit_candidate,
)


def _stub_classification(monkeypatch: pytest.MonkeyPatch, page_type: PageType) -> None:
    monkeypatch.setattr(path_heuristics, "classify_page", lambda _url: page_type)


def _fail_on_classification(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected_classifier(_url: str) -> PageType:
        pytest.fail("classify_page() should not be called for search-query paths")

    monkeypatch.setattr(path_heuristics, "classify_page", _unexpected_classifier)


def test_evaluate_path_heuristics_returns_expected_output_shape_for_content_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_classification(monkeypatch, PageType.THREAD)

    hints = evaluate_path_heuristics("https://example.com/posts/interesting-topic")

    assert hints.path_class == "content"
    assert isinstance(hints.priority_hint, int)
    assert hints.priority_hint > 0
    assert hints.revisit_hint in {"rapid", "normal", "slow", "rare"}
    assert hints.suppression_hint is None
    assert hints.should_render_hint is False
    assert isinstance(hints.reason_tags, tuple)
    assert "content" in hints.reason_tags
    assert "thread" in hints.reason_tags


def test_evaluate_path_heuristics_flags_low_value_search_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fail_on_classification(monkeypatch)

    hints = evaluate_path_heuristics("https://example.com/search?q=widgets&page=2")

    assert hints.path_class == "search"
    assert hints.priority_hint < 0
    assert hints.revisit_hint == "rare"
    assert hints.suppression_hint == "search-results"
    assert hints.should_render_hint is False
    assert {"search", "pagination", "query-search"} <= set(hints.reason_tags)


def test_evaluate_path_heuristics_suppresses_query_traps_without_page_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fail_on_classification(monkeypatch)

    hints = evaluate_path_heuristics(
        "https://example.com/products?color=red&color=blue&color=green&color=black&"
        "sort=price&view=grid&session=abc&ref=nav&debug=true"
    )

    assert hints.path_class == "query_trap"
    assert hints.priority_hint <= -60
    assert hints.revisit_hint == "rare"
    assert hints.suppression_hint == "query-trap"
    assert hints.should_render_hint is False
    assert "query-trap" in hints.reason_tags


def test_evaluate_path_heuristics_uses_light_stats_for_repeated_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_classification(monkeypatch, PageType.ARTICLE)
    now = datetime.now(UTC)
    state = LatestUrlState(
        last_attempted_at=now,
        last_http_status=503,
        last_error_kind="timeout",
        consecutive_failures=4,
    )

    hints = evaluate_path_heuristics("https://example.com/content/123", latest_state=state)

    assert hints.path_class == "content"
    assert hints.suppression_hint == "failure-backoff"
    assert hints.priority_hint < 0
    assert {"content", "article", "failure-backoff", "retry-candidate"} <= set(hints.reason_tags)


def test_candidate_helpers_detect_new_retry_and_revisit_states() -> None:
    now = datetime.now(UTC)
    revisit_at = now - timedelta(days=21)

    new_state = LatestUrlState()
    retry_state = LatestUrlState(
        last_attempted_at=now,
        last_http_status=503,
        last_error_kind="http_503",
        consecutive_failures=2,
    )
    revisit_state = LatestUrlState(
        last_attempted_at=revisit_at,
        last_success_at=revisit_at,
        last_capture_id=11,
        last_http_status=200,
        consecutive_failures=0,
    )

    assert is_new_candidate(new_state)
    assert not is_retry_candidate(new_state)
    assert not is_revisit_candidate(new_state)

    assert not is_new_candidate(retry_state)
    assert is_retry_candidate(retry_state)
    assert not is_revisit_candidate(retry_state)

    assert not is_new_candidate(revisit_state)
    assert not is_retry_candidate(revisit_state)
    assert is_revisit_candidate(revisit_state)


def test_retry_candidate_excludes_terminal_http_state(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_classification(monkeypatch, PageType.OTHER)
    terminal_state = LatestUrlState(
        last_attempted_at=datetime.now(UTC),
        last_http_status=404,
        last_error_kind="http_404",
        consecutive_failures=1,
    )

    assert not is_new_candidate(terminal_state)
    assert not is_retry_candidate(terminal_state)
    assert not is_revisit_candidate(terminal_state)

    hints = evaluate_path_heuristics("https://example.com/missing-page", latest_state=terminal_state)
    assert hints.suppression_hint == "terminal-http"
    assert "terminal-http" in hints.reason_tags


def test_evaluate_path_heuristics_strategy_hook_can_override_computed_hints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_classification(monkeypatch, PageType.ARTICLE)
    revisit_at = datetime.now(UTC) - timedelta(days=1)
    latest_state = LatestUrlState(
        last_attempted_at=revisit_at,
        last_success_at=revisit_at,
        last_capture_id=7,
        last_http_status=200,
    )
    observed: dict[str, object] = {}

    def strategy_hook(
        url: str,
        state: LatestUrlState,
        hints: PathHeuristicHints,
    ) -> PathHeuristicHints:
        observed["url"] = url
        observed["state"] = state
        observed["hints"] = hints
        return replace(
            hints,
            priority_hint=hints.priority_hint + 30,
            revisit_hint="rapid",
            suppression_hint="hooked",
            should_render_hint=False,
            reason_tags=hints.reason_tags + ("strategy-hook",),
        )

    result = evaluate_path_heuristics(
        "https://example.com/app/content/123",
        latest_state=latest_state,
        strategy_hook=strategy_hook,
    )

    assert observed["url"] == "https://example.com/app/content/123"
    assert observed["state"] == latest_state

    computed_hints = observed["hints"]
    assert isinstance(computed_hints, PathHeuristicHints)
    assert computed_hints.path_class == "content"
    assert computed_hints.priority_hint == 70
    assert computed_hints.revisit_hint == "normal"
    assert computed_hints.suppression_hint is None
    assert computed_hints.should_render_hint is True
    assert computed_hints.reason_tags == ("content", "article", "revisit-candidate")

    assert result.priority_hint == 100
    assert result.revisit_hint == "rapid"
    assert result.suppression_hint == "hooked"
    assert result.should_render_hint is False
    assert result.reason_tags == ("content", "article", "revisit-candidate", "strategy-hook")


def test_evaluate_path_heuristics_strategy_hook_can_decline_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_classification(monkeypatch, PageType.ARTICLE)
    url = "https://example.com/app/content/123"

    expected = evaluate_path_heuristics(url)
    actual = evaluate_path_heuristics(url, strategy_hook=lambda _url, _state, _hints: None)

    assert expected.should_render_hint is True
    assert actual == expected


def test_asset_urls_rank_low_but_are_never_suppressed(monkeypatch: pytest.MonkeyPatch) -> None:
    _fail_on_classification(monkeypatch)

    hints = evaluate_path_heuristics("https://example.com/static/logo.png")

    assert hints.path_class == "asset"
    assert hints.suppression_hint is None
    assert hints.priority_hint < 0
    assert hints.should_render_hint is False
    assert "asset" in hints.reason_tags


def test_asset_suffixes_come_from_the_url_filter_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    _stub_classification(monkeypatch, PageType.ARTICLE)

    font = evaluate_path_heuristics("https://example.com/fonts/body.woff2")
    pdf = evaluate_path_heuristics("https://example.com/papers/report.pdf")

    assert font.path_class == "asset"
    assert pdf.path_class == "content"


def test_admitted_asset_projects_to_an_executable_status() -> None:
    hints = evaluate_path_heuristics("https://example.com/img/banner.jpg")

    status = projected_status(
        latest_state=LatestUrlState(),
        hints=hints,
        eligible_by_domain=True,
        is_retry_candidate=is_retry_candidate,
        is_revisit_candidate=is_revisit_candidate,
    )

    assert status == "queued"
