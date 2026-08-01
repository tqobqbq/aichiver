from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    ApexDomain,
    ContentTypeCode,
    CrawlerScript,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    SchemeCode,
)
from webarchiver.db.session import Base
from webarchiver.site_ai.source_capture_provenance import (
    capture_evidence_rows,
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
    script_id: int = 1,
    trigger_type: str = "seed",
):
    capture = SimpleNamespace(
        id=capture_id,
        final_url=url,
        status=status,
        http_status=http_status,
        artifact_id=artifact_id,
        script_id=script_id,
        trigger_type=trigger_type,
        is_deleted=False,
    )
    url_row = SimpleNamespace(original_url=url)
    return capture, url_row, apex_id, content_type


def _post_capture(
    capture_id: int,
    *,
    url: str,
    content_type: str,
    apex_id: int = 7,
    response_artifact_id: int | None = 100,
):
    capture = SimpleNamespace(
        id=capture_id,
        final_url=url,
        status="completed",
        http_status=200,
        response_artifact_id=response_artifact_id,
        is_deleted=False,
    )
    return capture, SimpleNamespace(original_url=url), apex_id, content_type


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


def test_capture_evidence_rows_resolves_get_and_post_response_artifacts() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    with factory() as db:
        db.add_all(
            [
                ApexDomain(id=7, apex_hostname="example.test"),
                FullDomain(id=8, apex_domain_id=7, subdomain=None),
                SchemeCode(id=9, name="https"),
                ContentTypeCode(id=10, name="text/html"),
                ContentTypeCode(id=11, name="application/json"),
                CrawlerScript(id=12, script_path="/test/0.py"),
                GetUrl(
                    id=13,
                    full_domain_id=8,
                    scheme_code=9,
                    path="/items/1",
                    original_url="https://example.test/items/1",
                ),
                PostUrl(
                    id=14,
                    full_domain_id=8,
                    scheme_code=9,
                    path="/api/items/1",
                    request_content_type_code=11,
                    original_url="https://example.test/api/items/1",
                ),
                GetCapture(
                    id=15,
                    url_id=13,
                    script_id=12,
                    artifact_id=101,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                    content_type_code=10,
                ),
                PostCapture(
                    id=16,
                    url_id=14,
                    script_id=12,
                    request_body_id=99,
                    response_artifact_id=202,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                    content_type_code=11,
                ),
            ]
        )
        db.commit()

        rows = capture_evidence_rows(db, capture_ids={15, 16})

    by_id = {int(row[0].id): row for row in rows}
    assert set(by_id) == {15, 16}
    assert by_id[15][1].original_url == "https://example.test/items/1"
    assert by_id[15][2:] == (7, "text/html", "example.test")
    assert by_id[16][1].original_url == "https://example.test/api/items/1"
    assert by_id[16][2:] == (7, "application/json", "example.test")
    assert by_id[16][0].response_artifact_id == 202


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
    assert row["auxiliary"][0]["declaration"] == "declared_media"
    assert row["invalid"] == []
    assert row["counts"] == {
        "declared": 2,
        "primary": 1,
        "exact_primary": 1,
        "auxiliary": 1,
        "invalid": 0,
    }
    assert result["counts"]["primary_capture_count"] == 1
    assert result["counts"]["auxiliary_capture_count"] == 1


def test_host_recorded_cross_apex_media_is_valid_auxiliary_provenance() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1, 2],
        media_fields=["image_artifact_id"],
    )
    rows = [
        (*_capture(1, url=check.url, content_type="text/html"), "example.test"),
        (
            *_capture(
                2,
                url="https://cdn.other.test/image.jpg",
                content_type="image/jpeg",
                apex_id=8,
                script_id=0,
                trigger_type="manual",
            ),
            "other.test",
        ),
    ]

    with factory() as db:
        db.add(
            ApexDomain(
                id=7,
                apex_hostname="example.test",
                notes_json={"site_ai_live_capture_ids": [2]},
            )
        )
        db.commit()

        result = validate_source_capture_provenance(
            db,
            checks=[check],
            apex_domain_id=7,
            route_url=lambda url: "0.py" if url == check.url else None,
            capture_rows=lambda _db, *, capture_ids: [
                row for row in rows if row[0].id in capture_ids
            ],
        )

    assert result["passed"] is True
    [auxiliary] = result["checks"][0]["auxiliary"]
    assert auxiliary["capture_id"] == 2
    assert auxiliary["ownership"] == "host_recorded_live"
    assert auxiliary["declaration"] == "declared_media"


@pytest.mark.parametrize(
    ("live_ids", "script_id", "trigger_type"),
    [
        ([], 0, "manual"),
        ([2], 1, "manual"),
        ([2], 0, "seed"),
    ],
)
def test_unowned_cross_apex_media_is_rejected(
    live_ids,
    script_id,
    trigger_type,
) -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1, 2],
        media_fields=["image_artifact_id"],
    )
    rows = [
        (*_capture(1, url=check.url, content_type="text/html"), "example.test"),
        (
            *_capture(
                2,
                url="https://cdn.other.test/image.jpg",
                content_type="image/jpeg",
                apex_id=8,
                script_id=script_id,
                trigger_type=trigger_type,
            ),
            "other.test",
        ),
    ]

    result = validate_source_capture_provenance(
        object(),
        checks=[check],
        apex_domain_id=7,
        route_url=lambda url: "0.py" if url == check.url else None,
        capture_rows=lambda _db, *, capture_ids: [
            row for row in rows if row[0].id in capture_ids
        ],
        host_recorded_live_capture_ids=live_ids,
    )

    assert result["passed"] is False
    assert result["checks"][0]["invalid"][0]["reason"] == "wrong_apex"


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
    assert (
        allowed["checks"][0]["auxiliary"][0]["declaration"]
        == "runtime_enrichment"
    )
    assert allowed["checks"][0]["runtime_enrichment_fields"] == ["body"]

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


def test_post_response_artifact_is_valid_structured_auxiliary_provenance() -> None:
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
            _post_capture(
                2,
                url="https://example.test/api/items/1",
                content_type="application/json",
                response_artifact_id=202,
            ),
        ],
        runtime_fields={"0.py": ["body"]},
    )

    assert result["passed"] is True
    [auxiliary] = result["checks"][0]["auxiliary"]
    assert auxiliary["capture_kind"] == "post"
    assert auxiliary["artifact_id"] == 202
    assert auxiliary["declaration"] == "runtime_enrichment"


def test_capture_id_bounds_fail_closed_before_querying_unbounded_rows() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1, 2, 3],
        media_fields=[],
    )
    queried: list[set[int]] = []

    def capture_rows(_db, *, capture_ids):
        queried.append(set(capture_ids))
        return [
            _capture(1, url=check.url, content_type="text/html"),
            _capture(
                2,
                url="https://example.test/api/items/1",
                content_type="application/json",
            ),
        ]

    result = validate_source_capture_provenance(
        object(),
        checks=[check],
        apex_domain_id=7,
        route_url=lambda _url: "0.py",
        capture_rows=capture_rows,
        runtime_enrichment_fields_by_crawler={"0.py": ["body"]},
        max_capture_ids_per_check=2,
    )

    assert queried == [{1, 2}]
    assert result["passed"] is False
    assert result["checks"][0]["issues"] == ["capture_id_limit_exceeded"]
    assert result["bounds"]["max_capture_ids_per_check"] == 2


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


def test_auxiliary_redirect_outside_declared_apex_is_rejected() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1, 2],
        media_fields=[],
    )
    page = (*_capture(1, url=check.url, content_type="text/html"), "example.test")
    api = (
        *_capture(
            2,
            url="https://unrelated.test/api/items/1",
            content_type="application/json",
        ),
        "example.test",
    )
    result = _run(
        [check],
        [page, api],
        runtime_fields={"0.py": ["body"]},
    )

    assert result["passed"] is False
    assert result["checks"][0]["invalid"][0]["reason"] == "redirected_outside_apex"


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


def test_primary_capture_must_match_the_check_url_not_only_the_router() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1],
        media_fields=[],
    )
    result = _run(
        [check],
        [_capture(1, url="https://example.test/items/2", content_type="text/html")],
    )

    assert result["passed"] is False
    row = result["checks"][0]
    assert row["passed"] is False
    assert row["counts"]["primary"] == 1
    assert row["counts"]["exact_primary"] == 0
    assert row["issues"] == ["url_mismatch"]


def test_primary_url_matches_utf8_percent_encoded_persisted_path() -> None:
    check = SimpleNamespace(
        url="https://example.test/tags/日本語/novels?a=一&b=2",
        crawler="0.py",
        source_capture_ids=[1],
        media_fields=[],
    )
    result = _run(
        [check],
        [
            _capture(
                1,
                url=(
                    "https://example.test/tags/"
                    "%E6%97%A5%E6%9C%AC%E8%AA%9E/novels?b=2&a=%E4%B8%80"
                ),
                content_type="text/html",
            )
        ],
    )

    assert result["passed"] is True
    assert result["checks"][0]["counts"]["exact_primary"] == 1


def test_primary_url_does_not_decode_reserved_path_slash() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/a%2Fb",
        crawler="0.py",
        source_capture_ids=[1],
        media_fields=[],
    )
    result = _run(
        [check],
        [_capture(1, url="https://example.test/items/a/b", content_type="text/html")],
    )

    assert result["passed"] is False
    assert result["checks"][0]["issues"] == ["url_mismatch"]


def test_unusable_capture_reports_bounded_platform_failure_reason() -> None:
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
                http_status=503,
            )
        ],
    )

    invalid = result["checks"][0]["invalid"][0]
    assert invalid["reason"] == "unusable"
    assert invalid["failure_reason"] == "http_not_successful"
    assert result["reason_counts"]["http_not_successful"] == 1


def test_duplicate_capture_resolution_fails_as_ambiguous() -> None:
    check = SimpleNamespace(
        url="https://example.test/items/1",
        crawler="0.py",
        source_capture_ids=[1],
        media_fields=[],
    )
    row = _capture(1, url=check.url, content_type="text/html")
    result = _run([check], [row, row])

    assert result["passed"] is False
    assert result["checks"][0]["invalid"] == [
        {"capture_id": 1, "reason": "ambiguous"}
    ]
    assert any("source_capture_ambiguous=1" in issue for issue in result["issues"])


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
