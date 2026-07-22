from __future__ import annotations

from types import SimpleNamespace

import pytest

from webarchiver.site_ai.source_capture_provenance import (
    validate_source_capture_provenance,
)


def _capture(
    capture_id: int,
    *,
    url: str,
    content_type: str,
    apex_id: int = 7,
    status: str = "completed",
    http_status: int | None = 200,
    artifact_id: int | None = 100,
):
    capture = SimpleNamespace(
        id=capture_id,
        final_url=url,
        status=status,
        http_status=http_status,
        artifact_id=artifact_id,
        is_deleted=False,
    )
    url_row = SimpleNamespace(original_url=url)
    return capture, url_row, apex_id, content_type


def _run(checks, rows, *, runtime_fields=None):
    def capture_rows(_db, *, capture_ids):
        return [row for row in rows if int(row[0].id) in capture_ids]

    return validate_source_capture_provenance(
        object(),
        checks=checks,
        apex_domain_id=7,
        route_url=lambda url: "0.py" if url.startswith("https://example.test/") else None,
        capture_rows=capture_rows,
        runtime_enrichment_fields_by_crawler=runtime_fields,
    )


def test_page_and_declared_media_capture_are_classified_separately() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1, 2],
        media_fields=["image_artifact_id"],
    )
    result = _run(
        [check],
        [
            _capture(1, url=check.url, content_type="text/html; charset=utf-8"),
            _capture(2, url="https://cdn.example.test/image.jpg", content_type="image/jpeg"),
        ],
    )

    assert result["passed"] is True
    row = result["checks"][0]
    assert [item["capture_id"] for item in row["primary"]] == [1]
    assert [item["capture_id"] for item in row["auxiliary"]] == [2]
    assert row["invalid"] == []


def test_json_auxiliary_requires_runtime_enrichment_declaration() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1, 2],
        media_fields=[],
    )
    rows = [
        _capture(1, url=check.url, content_type="text/html"),
        _capture(2, url="https://api.example.test/item/1", content_type="application/json"),
    ]

    denied = _run([check], rows)
    assert denied["passed"] is False
    assert any(
        "source_capture_auxiliary_not_declared=2" in issue
        for issue in denied["issues"]
    )

    allowed = _run([check], rows, runtime_fields={"0.py": ["body"]})
    assert allowed["passed"] is True
    assert allowed["checks"][0]["auxiliary"][0]["capture_id"] == 2

    platform_only = _run([check], rows, runtime_fields={"0.py": ["crawl_time"]})
    assert platform_only["passed"] is False
    assert any(
        "source_capture_auxiliary_not_declared=2" in issue
        for issue in platform_only["issues"]
    )


def test_vendor_json_auxiliary_is_structured_api_evidence() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1, 2],
        media_fields=[],
    )
    result = _run(
        [check],
        [
            _capture(1, url=check.url, content_type="text/html"),
            _capture(
                2,
                url="https://api.example.test/item/1",
                content_type="application/vnd.api+json; charset=utf-8",
            ),
        ],
        runtime_fields={"0.py": ["body"]},
    )

    assert result["passed"] is True
    assert result["checks"][0]["auxiliary"][0]["capture_id"] == 2


def test_unstructured_auxiliary_is_rejected_with_runtime_enrichment() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1, 2],
        media_fields=[],
    )
    result = _run(
        [check],
        [
            _capture(1, url=check.url, content_type="text/html"),
            _capture(2, url="https://api.example.test/item/1", content_type="text/plain"),
        ],
        runtime_fields={"0.py": ["body"]},
    )

    assert result["passed"] is False
    assert any(
        "source_capture_auxiliary_not_declared=2" in issue
        for issue in result["issues"]
    )


def test_missing_failed_wrong_apex_and_unrouted_html_are_rejected() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1, 2, 3, 4, 5],
        media_fields=["image_artifact_id"],
    )
    failed = _capture(
        2,
        url="https://example.test/failed",
        content_type="text/html",
        status="failed",
    )
    wrong_apex = _capture(
        3,
        url="https://other.test/item",
        content_type="text/html",
        apex_id=99,
    )
    unrouted = _capture(
        4,
        url="https://other.example.test/item",
        content_type="text/html",
    )
    result = _run(
        [check],
        [
            _capture(1, url=check.url, content_type="text/html"),
            failed,
            wrong_apex,
            unrouted,
        ],
    )

    assert result["passed"] is False
    assert "https://example.test/items/1:source_capture_missing=5" in result["issues"]
    assert "https://example.test/items/1:source_capture_unusable=2" in result["issues"]
    assert "https://example.test/items/1:source_capture_wrong_apex=3" in result["issues"]
    assert "https://example.test/items/1:source_capture_route_mismatch=4" in result["issues"]


def test_auxiliary_only_check_still_requires_a_primary_page() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1],
        media_fields=["image_artifact_id"],
    )
    result = _run(
        [check],
        [_capture(1, url="https://cdn.example.test/image.jpg", content_type="image/jpeg")],
    )

    assert result["passed"] is False
    assert any("source_capture_no_primary_page" in issue for issue in result["issues"])


@pytest.mark.parametrize("artifact_id", [True, 0, -1, None])
def test_capture_requires_a_positive_non_boolean_artifact_id(artifact_id: object) -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1],
        media_fields=[],
    )
    result = _run(
        [check],
        [
            _capture(
                1,
                url=check.url,
                content_type="text/html",
                artifact_id=artifact_id,
            )
        ],
    )

    assert result["passed"] is False
    assert f"{check.url}:source_capture_unusable=1" in result["issues"]
