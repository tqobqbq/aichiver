from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from webarchiver.db.enums import CaptureStatus, TriggerType
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    Base,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    SchemeCode,
    SiteAiPackage,
)
from webarchiver.site_ai.tool_evidence import (
    _apex_html_samples,
    _decode_html_artifact,
    _is_html_content_type,
)
from webarchiver.site_ai.tool_queries_sql import _artifact_belongs_to_context
from webarchiver.site_ai.tools import SiteAiToolContext, write_capture_candidates


@pytest.fixture
def db() -> Session:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_evidence(db: Session) -> dict[str, bytes]:
    utf8_html = "<html><main>first</main></html>".encode()
    japanese_html = "<html><main>二番</main></html>".encode("shift_jis")
    json_bytes = b'{"ignored":true}'
    other_apex_html = b"<html><main>other apex</main></html>"
    failed_html = b"<html><main>failed request</main></html>"
    payloads = [
        utf8_html,
        japanese_html,
        json_bytes,
        other_apex_html,
        failed_html,
    ]
    artifacts = [
        Artifact(
            id=index,
            file_id=1,
            offset=index * 100,
            size_bytes=len(payload),
            content_hash=f"{index:032x}",
        )
        for index, payload in enumerate(payloads, start=1)
    ]
    db.add_all(
        [
            SiteAiPackage(id=0, status="active"),
            ApexDomain(
                id=1,
                apex_hostname="example.com",
                notes_json={"site_ai_live_capture_ids": [2, 4]},
            ),
            ApexDomain(id=2, apex_hostname="other.example"),
            FullDomain(id=1, apex_domain_id=1, subdomain=None),
            FullDomain(id=2, apex_domain_id=2, subdomain=None),
            SchemeCode(id=1, name="https"),
            ContentTypeCode(id=1, name="text/html; charset=utf-8"),
            ContentTypeCode(
                id=2,
                name="application/xhtml+xml; charset=shift_jis",
            ),
            ContentTypeCode(id=3, name="application/json"),
            ArtifactFile(id=1, written_bytes=10_000),
            *artifacts,
            GetUrl(
                id=1,
                full_domain_id=1,
                scheme_code=1,
                path="/first",
                original_url="https://example.com/first",
            ),
            GetUrl(
                id=2,
                full_domain_id=1,
                scheme_code=1,
                path="/second",
                original_url="https://example.com/second",
            ),
            GetUrl(
                id=3,
                full_domain_id=1,
                scheme_code=1,
                path="/data",
                original_url="https://example.com/data",
            ),
            GetUrl(
                id=4,
                full_domain_id=2,
                scheme_code=1,
                path="/other",
                original_url="https://other.example/other",
            ),
            GetUrl(
                id=5,
                full_domain_id=1,
                scheme_code=1,
                path="/failed",
                original_url="https://example.com/failed",
            ),
            GetCapture(
                id=1,
                url_id=1,
                artifact_id=1,
                status=CaptureStatus.COMPLETED,
                http_status=200,
                content_type_code=1,
            ),
            GetCapture(
                id=2,
                url_id=2,
                artifact_id=2,
                status=CaptureStatus.COMPLETED,
                http_status=200,
                content_type_code=2,
            ),
            GetCapture(
                id=3,
                url_id=3,
                artifact_id=3,
                status=CaptureStatus.COMPLETED,
                http_status=200,
                content_type_code=3,
            ),
            GetCapture(
                id=4,
                url_id=4,
                artifact_id=4,
                trigger_type=TriggerType.MANUAL,
                status=CaptureStatus.COMPLETED,
                http_status=200,
                content_type_code=1,
            ),
            GetCapture(
                id=5,
                url_id=5,
                artifact_id=5,
                status=CaptureStatus.COMPLETED,
                http_status=503,
                content_type_code=1,
            ),
        ]
    )
    db.commit()
    return {
        artifact.storage_path: payload
        for artifact, payload in zip(artifacts, payloads, strict=True)
    }


def test_archive_html_samples_filter_decode_and_preserve_explicit_order(
    db: Session,
) -> None:
    payloads = _seed_evidence(db)
    storage = SimpleNamespace(get_bytes=lambda path: payloads[path])
    context = SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.com",
        storage=storage,
    )

    samples = _apex_html_samples(context, 5, capture_ids=[2, 5, 3, 1, 4])

    assert [sample["capture_id"] for sample in samples] == [2, 1]
    assert "二番" in str(samples[0]["html"])
    assert write_capture_candidates(context, limit=2) == [
        {"capture_id": 2, "url": "https://example.com/second"},
        {"capture_id": 1, "url": "https://example.com/first"},
    ]


def test_html_helpers_are_narrow_and_missing_artifacts_are_ignored() -> None:
    assert _is_html_content_type(" Text/HTML ; charset=UTF-8 ")
    assert _is_html_content_type("application/xhtml+xml")
    assert not _is_html_content_type("application/json")
    def missing(_path: str) -> bytes:
        raise FileNotFoundError

    storage = SimpleNamespace(get_bytes=missing)
    assert (
        _decode_html_artifact(
            storage,
            storage_path="missing",
            content_type="text/html",
        )
        is None
    )


def test_host_issued_cross_origin_live_capture_authorizes_its_artifact(
    db: Session,
) -> None:
    _seed_evidence(db)
    context = SimpleNamespace(db=db, apex_domain_id=1)

    assert _artifact_belongs_to_context(context, 4)
    apex = db.get(ApexDomain, 1)
    assert apex is not None
    apex.notes_json = {"site_ai_live_capture_ids": [2]}
    db.flush()
    assert not _artifact_belongs_to_context(context, 4)
