from __future__ import annotations

import json

from webarchiver.site_ai.induction_groups import (
    induction_capture_groups,
    induction_route_pattern,
)


_DOM = '<main class="record"><h1 data-id="x">Title</h1></main>'


def test_route_pattern_groups_query_fragment_and_numeric_or_uuid_ids() -> None:
    assert induction_route_pattern(
        "https://EXAMPLE.test/items/17?view=full#reader"
    ) == "https://example.test/items/{id}"
    assert induction_route_pattern(
        "https://example.test/items/23?view=compact"
    ) == "https://example.test/items/{id}"
    assert induction_route_pattern(
        "https://example.test/works/550e8400-e29b-41d4-a716-446655440000"
    ) == "https://example.test/works/{id}"


def test_groups_require_same_literal_route_family_and_exact_dom_shape() -> None:
    groups = induction_capture_groups(
        [
            {
                "capture_id": 1,
                "url": "https://example.test/items/1?view=full",
                "html": _DOM,
            },
            {
                "capture_id": 2,
                "url": "https://example.test/items/2#reader",
                "html": _DOM.replace("Title", "Another"),
            },
            {
                "capture_id": 3,
                "url": "https://example.test/listings/3",
                "html": _DOM,
            },
            {
                "capture_id": 4,
                "url": "https://example.test/items/4",
                "html": '<main class="record"><article>Different DOM</article></main>',
            },
        ]
    )

    assert [group["capture_ids"] for group in groups] == [[1, 2], [4], [3]]
    assert groups[0]["ready_for_induction"] is True
    assert all(group["ready_for_induction"] is False for group in groups[1:])
    encoded = json.dumps(groups)
    assert "Title" not in encoded
    assert "Different DOM" not in encoded
    assert "html" not in encoded


def test_duplicate_capture_id_cannot_manufacture_readiness() -> None:
    groups = induction_capture_groups(
        [
            {
                "capture_id": 7,
                "url": "https://example.test/items/7",
                "html": _DOM,
            },
            {
                "capture_id": 7,
                "url": "https://example.test/items/8",
                "html": _DOM,
            },
        ]
    )

    assert len(groups) == 1
    assert groups[0]["capture_ids"] == [7]
    assert groups[0]["ready_for_induction"] is False


def test_group_reports_route_instance_diversity_and_recommended_order() -> None:
    [group] = induction_capture_groups(
        [
            {
                "capture_id": 1,
                "url": "https://EXAMPLE.test/items?page=1#top",
                "html": _DOM,
            },
            {
                "capture_id": 2,
                "url": "https://example.test/items?page=1#later",
                "html": _DOM.replace("Title", "Reloaded"),
            },
            {
                "capture_id": 3,
                "url": "https://example.test/items?page=2",
                "html": _DOM.replace("Title", "Next"),
            },
        ]
    )

    assert group["distinct_url_count"] == 2
    assert group["recommended_capture_ids"] == [1, 3, 2]
    assert group["evidence_quality"] == "route_instance_diverse"


def test_temporal_duplicates_remain_compatible_but_are_identified() -> None:
    [group] = induction_capture_groups(
        [
            {"capture_id": 7, "url": "https://example.test/items/7", "html": _DOM},
            {
                "capture_id": 8,
                "url": "https://example.test/items/7#reload",
                "html": _DOM.replace("Title", "Later"),
            },
        ]
    )

    assert group["ready_for_induction"] is True
    assert group["distinct_url_count"] == 1
    assert group["recommended_capture_ids"] == [7, 8]
    assert group["evidence_quality"] == "temporal_only"
