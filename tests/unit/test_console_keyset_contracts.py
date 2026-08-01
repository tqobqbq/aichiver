from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.api.routes_domains import list_apex_domains, list_domain_captures
from webarchiver.api.routes_executions import recent_executions
from webarchiver.api.routes_site_ai import list_site_ai_packages
from webarchiver.api.routes_topic_review import page_label_history, review_queue
from webarchiver.db.enums import CaptureStatus, TopicPageLabel
from webarchiver.db.models import (
    ApexDomain,
    Base,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    ScriptTrial,
    SiteAiPackage,
    TopicPageLabelRecord,
)


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, expire_on_commit=False)
    with Session() as session:
        yield session


def test_domain_cursor_is_ordered_and_bound_to_filters(db) -> None:
    db.add_all([_apex(1, "beta.example"), _apex(2, "alpha.example"), _apex(3, "gamma.example")])
    db.commit()

    first = list_apex_domains(q="", status=None, cursor=None, limit=2, db=db)
    assert [item["apex_hostname"] for item in first["items"]] == ["alpha.example", "beta.example"]
    assert first["has_more"] is True

    db.add(_apex(4, "aardvark.example"))
    db.commit()
    second = list_apex_domains(q="", status=None, cursor=str(first["next_cursor"]), limit=2, db=db)
    assert [item["apex_hostname"] for item in second["items"]] == ["gamma.example"]
    assert second["next_cursor"] is None

    with pytest.raises(HTTPException) as exc_info:
        list_apex_domains(q="example", status=None, cursor=str(first["next_cursor"]), limit=2, db=db)
    assert exc_info.value.status_code == 400
    assert exc_info.value.detail["reason"] == "invalid_cursor"
    assert (
        exc_info.value.detail["message"]
        == "The cursor does not match the current filters. Reload the filtered list."
    )


def test_domain_capture_cursor_joins_get_and_post_identities_without_cross_domain_leakage(db) -> None:
    now = datetime(2026, 7, 30, 8, 0, tzinfo=UTC)
    db.add_all([_apex(1, "one.example"), _apex(2, "two.example")])
    db.add_all(
        [
            FullDomain(id=11, apex_domain_id=1, subdomain=None, is_deleted=False),
            FullDomain(id=22, apex_domain_id=2, subdomain=None, is_deleted=False),
            GetUrl(id=101, full_domain_id=11, scheme_code=1, path="/get", original_url="https://one.example/get", is_deleted=False),
            PostUrl(id=201, full_domain_id=11, scheme_code=1, path="/post", request_content_type_code=1, original_url="https://one.example/post", is_deleted=False),
            GetUrl(id=102, full_domain_id=22, scheme_code=1, path="/get", original_url="https://two.example/get", is_deleted=False),
            PostUrl(id=202, full_domain_id=22, scheme_code=1, path="/post", request_content_type_code=1, original_url="https://two.example/post", is_deleted=False),
            _get_capture(5, now, url_id=101),
            _post_capture(10, now + timedelta(seconds=1), url_id=201),
            _get_capture(50, now + timedelta(seconds=10), url_id=102),
            _post_capture(60, now + timedelta(seconds=11), url_id=202),
        ]
    )
    db.commit()

    first = list_domain_captures(apex_domain_id=1, cursor=None, limit=1, db=db)
    assert [(item["kind"], item["id"]) for item in first["items"]] == [("post", 10)]
    assert first["has_more"] is True
    assert first["domain"]["apex_hostname"] == "one.example"

    db.add(_post_capture(11, now + timedelta(seconds=20), url_id=201))
    db.commit()
    second = list_domain_captures(
        apex_domain_id=1,
        cursor=str(first["next_cursor"]),
        limit=1,
        db=db,
    )
    assert [(item["kind"], item["id"]) for item in second["items"]] == [("get", 5)]
    assert second["has_more"] is False

    with pytest.raises(HTTPException) as exc_info:
        list_domain_captures(
            apex_domain_id=2,
            cursor=str(first["next_cursor"]),
            limit=1,
            db=db,
        )
    assert exc_info.value.detail["reason"] == "invalid_cursor"


def test_site_ai_cursor_excludes_newer_concurrent_packages(db) -> None:
    db.add_all([_site_package(1), _site_package(3), _site_package(5), _site_package(7, status="approved")])
    db.commit()

    first = list_site_ai_packages(status="candidate", cursor=None, limit=2, db=db)
    assert [item["id"] for item in first["items"]] == [5, 3]
    assert first["has_more"] is True

    db.add(_site_package(6))
    db.commit()
    second = list_site_ai_packages(status="candidate", cursor=str(first["next_cursor"]), limit=2, db=db)
    assert [item["id"] for item in second["items"]] == [1]
    assert second["has_more"] is False


def test_topic_review_uses_the_complete_score_key_and_has_readable_history(db) -> None:
    db.add_all(
        [
            _url(1, topic_score=90, uncertainty=10, score=10),
            _url(2, topic_score=80, uncertainty=90, score=50),
            _url(3, topic_score=80, uncertainty=90, score=50),
            _url(4, topic_score=70, uncertainty=10, score=10),
        ]
    )
    db.commit()

    first = review_queue(cursor=None, limit=2, db=db)
    assert [item["url_id"] for item in first["items"]] == [1, 2]

    db.add(_url(5, topic_score=100, uncertainty=100, score=100))
    db.commit()
    second = review_queue(cursor=str(first["next_cursor"]), limit=2, db=db)
    assert [item["url_id"] for item in second["items"]] == [3, 4]

    now = datetime(2026, 7, 30, 8, 0, tzinfo=UTC)
    db.add_all(
        [
            TopicPageLabelRecord(
                id=10,
                url_id=1,
                label=TopicPageLabel.WEAK,
                reviewer="alice",
                evidence_json={"note": "first pass"},
                created_at=now,
            ),
            TopicPageLabelRecord(
                id=11,
                url_id=1,
                label=TopicPageLabel.STRONG,
                reviewer="alice",
                evidence_json={"note": "corrected"},
                created_at=now + timedelta(microseconds=1),
            ),
        ]
    )
    db.commit()

    history_first = page_label_history(url_id=1, cursor=None, limit=1, db=db)
    assert [item["id"] for item in history_first["items"]] == [11]
    assert history_first["latest"]["label"] == "strong"
    assert history_first["subject"]["url"] == "https://example.test/1"
    history_second = page_label_history(
        url_id=1,
        cursor=str(history_first["next_cursor"]),
        limit=1,
        db=db,
    )
    assert [item["id"] for item in history_second["items"]] == [10]
    assert history_second["latest"]["id"] == 11


def test_recent_executions_are_one_stable_cross_table_stream(db) -> None:
    now = datetime(2026, 7, 30, 9, 0, tzinfo=UTC)
    db.add_all(
        [
            _get_capture(2, now),
            _post_capture(1, now),
            _trial(1, now),
            _get_capture(1, now - timedelta(seconds=1)),
        ]
    )
    db.commit()

    first = recent_executions(cursor=None, limit=2, db=db)
    assert [(item["kind"], item["id"]) for item in first["items"]] == [("get", 2), ("post", 1)]
    assert first["has_more"] is True

    db.add(_trial(3, now + timedelta(seconds=1)))
    db.commit()
    second = recent_executions(cursor=str(first["next_cursor"]), limit=2, db=db)
    assert [(item["kind"], item["id"]) for item in second["items"]] == [("trial", 1), ("get", 1)]
    assert second["next_cursor"] is None


def _apex(identifier: int, hostname: str) -> ApexDomain:
    return ApexDomain(
        id=identifier,
        apex_hostname=hostname,
        status="active",
        seen_http=False,
        seen_https=True,
        crawl_count=0,
        success_count=0,
        failure_count=0,
        route_script_id=0,
        is_deleted=False,
    )


def _site_package(identifier: int, *, status: str = "candidate") -> SiteAiPackage:
    return SiteAiPackage(
        id=identifier,
        apex_domain_id=1,
        apex_hostname="example.test",
        package_path=f"/tmp/site-ai/{identifier}",
        package_version=f"v{identifier}",
        status=status,
    )


def _url(identifier: int, *, topic_score: int, uncertainty: int, score: int) -> GetUrl:
    return GetUrl(
        id=identifier,
        full_domain_id=1,
        scheme_code=1,
        path=f"/{identifier}",
        original_url=f"https://example.test/{identifier}",
        topic_score=topic_score,
        uncertainty=uncertainty,
        score=score,
        is_deleted=False,
    )


def _get_capture(identifier: int, created_at: datetime, *, url_id: int | None = None) -> GetCapture:
    return GetCapture(
        id=identifier,
        url_id=url_id if url_id is not None else identifier,
        script_id=1,
        status=CaptureStatus.COMPLETED,
        final_url=f"https://example.test/get/{identifier}",
        finished_at=created_at,
        created_at=created_at,
        is_deleted=False,
    )


def _post_capture(identifier: int, created_at: datetime, *, url_id: int | None = None) -> PostCapture:
    return PostCapture(
        id=identifier,
        url_id=url_id if url_id is not None else identifier,
        script_id=1,
        request_body_id=1,
        status=CaptureStatus.COMPLETED,
        final_url=f"https://example.test/post/{identifier}",
        finished_at=created_at,
        created_at=created_at,
        is_deleted=False,
    )


def _trial(identifier: int, created_at: datetime) -> ScriptTrial:
    return ScriptTrial(
        id=identifier,
        script_id=1,
        capture_kind="get",
        capture_id=identifier,
        success=True,
        self_validation_passed=True,
        created_at=created_at,
    )
