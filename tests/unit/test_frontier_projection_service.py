from __future__ import annotations

from datetime import UTC, datetime
from webarchiver.application.frontier_projection_service import dedupe_projected_items, normalize_frontier_row
from webarchiver.application.frontier_types import RuntimeFrontierItem
from webarchiver.db.models import ApexDomain, FullDomain, TopicFrontierState, Url
from webarchiver.scheduler.path_heuristics import PathHeuristicHints


def test_normalize_frontier_row_accepts_rows_with_or_without_frontier_state() -> None:
    url = _url(1, "https://example.com/a")
    full_domain = FullDomain(id=2, apex_domain_id=3)
    apex = ApexDomain(id=3, apex_hostname="example.com")
    state = TopicFrontierState(url_id=1)

    with_state = normalize_frontier_row((url, full_domain, apex, state))
    without_state = normalize_frontier_row((url, full_domain, apex))

    assert with_state is not None
    assert with_state.url is url
    assert with_state.frontier_state is state
    assert without_state is not None
    assert without_state.frontier_state is None
    assert normalize_frontier_row((url, full_domain)) is None
    assert normalize_frontier_row(None) is None


def test_dedupe_projected_items_updates_duplicate_cluster_and_suppresses_when_requested() -> None:
    first_state = TopicFrontierState(url_id=1)
    duplicate_state = TopicFrontierState(url_id=2)
    first = _item(1, "https://example.com/a", state=first_state)
    duplicate = _item(2, "https://example.com/a#fragment", state=duplicate_state)

    result = dedupe_projected_items([first, duplicate], include_suppressed=True)

    assert result == [first, duplicate]
    assert first.canonical_key == duplicate.canonical_key
    assert first_state.duplicate_cluster_key == duplicate_state.duplicate_cluster_key
    assert duplicate.status == "suppressed"
    assert duplicate.eligible_by_domain is False
    assert duplicate.duplicate_of_frontier_id == 1
    assert duplicate.hints.suppression_hint == "duplicate-canonical-url"
    assert "duplicate-canonical-url" in duplicate.hints.reason_tags


def test_dedupe_projected_items_drops_duplicate_when_suppressed_items_are_excluded() -> None:
    result = dedupe_projected_items(
        [
            _item(1, "https://example.com/a"),
            _item(2, "https://example.com/a#fragment"),
        ],
        include_suppressed=False,
    )

    assert [item.frontier_id for item in result] == [1]


def _item(frontier_id: int, url: str, *, state: TopicFrontierState | None = None) -> RuntimeFrontierItem:
    return RuntimeFrontierItem(
        frontier_id=frontier_id,
        url=_url(frontier_id, url),
        full_domain=FullDomain(id=frontier_id, apex_domain_id=1),
        apex_domain=ApexDomain(id=1, apex_hostname="example.com"),
        hints=PathHeuristicHints(
            path_class="content",
            priority_hint=50,
            revisit_hint="normal",
            suppression_hint=None,
            should_render_hint=False,
            reason_tags=("content",),
        ),
        status="queued",
        eligible_by_domain=True,
        next_eligible_at=None,
        attempt_count=0,
        frontier_state=state,
    )


def _url(url_id: int, original_url: str) -> Url:
    return Url(
        id=url_id,
        original_url=original_url,
        scheme_code=2,
        method_code=1,
        full_domain_id=1,
        path="/",
        is_deleted=False,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
