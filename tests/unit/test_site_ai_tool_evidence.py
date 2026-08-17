from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from webarchiver.artifact_identity import artifact_content_key
from webarchiver.artifact_locator import pack_artifact_id
from webarchiver.capture_identity import pack_capture_id
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    SiteAiPackage,
)
from webarchiver.site_ai import tool_evidence as tool_evidence_module
from webarchiver.site_ai import tools as tools_module
from webarchiver.site_ai.tool_evidence import (
    _apex_html_samples,
    _decode_html_artifact,
    _is_html_content_type,
)
from webarchiver.site_ai.tool_queries_sql import _artifact_belongs_to_context
from webarchiver.site_ai.tools import SiteAiToolContext, write_capture_candidates
from webarchiver.url_identity import path_digest
from webarchiver.time import encode_project_second


@pytest.fixture
def db(postgres_session: Session) -> Session:
    return postgres_session


def _seed_evidence(
    db: Session,
) -> tuple[dict[str, bytes], dict[int, int], dict[int, int]]:
    captured_at = datetime.now(UTC)
    captured_second = encode_project_second(captured_at)
    capture_ids = {
        index: pack_capture_id(captured_second, 0, index)
        for index in range(1, 6)
    }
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
    artifact_ids = {
        index: pack_artifact_id(1, index * 100)
        for index in range(1, len(payloads) + 1)
    }
    artifacts = [
        Artifact(
            id=artifact_ids[index],
            content_key=artifact_content_key(payload),
        )
        for index, payload in enumerate(payloads, start=1)
    ]
    db.add(SiteAiPackage(id=0, is_active=True))
    db.flush()
    db.add_all(
        [
            ApexDomain(
                id=1,
                apex_hostname="example.com",
                notes_json={
                    "site_ai_live_capture_ids": [capture_ids[2], capture_ids[4]]
                },
            ),
            ApexDomain(id=2, apex_hostname="other.example"),
            ContentTypeCode(id=1, name="text/html; charset=utf-8"),
            ContentTypeCode(
                id=2,
                name="application/xhtml+xml; charset=shift_jis",
            ),
            ContentTypeCode(id=3, name="application/json"),
            ArtifactFile(id=1, written_bytes=10_000),
        ]
    )
    db.flush()
    db.add_all(
        [
            FullDomain(id=1, apex_domain_id=1, subdomain=None),
            FullDomain(id=2, apex_domain_id=2, subdomain=None),
            *artifacts,
        ]
    )
    db.flush()
    db.add_all(
        [
            GetUrl(
                id=1,
                full_domain_id=1,
                is_https=True,
                path="/first",
                path_digest=path_digest("/first"),
            ),
            GetUrl(
                id=2,
                full_domain_id=1,
                is_https=True,
                path="/second",
                path_digest=path_digest("/second"),
            ),
            GetUrl(
                id=3,
                full_domain_id=1,
                is_https=True,
                path="/data",
                path_digest=path_digest("/data"),
            ),
            GetUrl(
                id=4,
                full_domain_id=2,
                is_https=True,
                path="/other",
                path_digest=path_digest("/other"),
            ),
            GetUrl(
                id=5,
                full_domain_id=1,
                is_https=True,
                path="/failed",
                path_digest=path_digest("/failed"),
            ),
        ]
    )
    db.flush()
    db.add_all(
        [
            GetCapture(
                id=capture_ids[1],
                url_id=1,
                artifact_id=artifact_ids[1],
                http_status=200,
                content_type_code=1,
            ),
            GetCapture(
                id=capture_ids[2],
                url_id=2,
                artifact_id=artifact_ids[2],
                http_status=200,
                content_type_code=2,
            ),
            GetCapture(
                id=capture_ids[3],
                url_id=3,
                artifact_id=artifact_ids[3],
                http_status=200,
                content_type_code=3,
            ),
            GetCapture(
                id=capture_ids[4],
                url_id=4,
                artifact_id=artifact_ids[4],
                http_status=200,
                content_type_code=1,
            ),
            GetCapture(
                id=capture_ids[5],
                url_id=5,
                artifact_id=artifact_ids[5],
                http_status=503,
                content_type_code=1,
            ),
        ]
    )
    db.commit()
    return (
        {
            artifact.storage_path: payload
            for artifact, payload in zip(artifacts, payloads, strict=True)
        },
        capture_ids,
        artifact_ids,
    )


def test_archive_html_samples_filter_decode_and_preserve_explicit_order(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payloads, capture_ids, _artifact_ids = _seed_evidence(db)
    monkeypatch.setattr(
        tool_evidence_module.capture_lookup,
        "read_selection_bytes",
        lambda selection: payloads[selection.artifact.storage_path],
    )
    storage = SimpleNamespace(get_bytes=lambda path: payloads[path])
    context = SiteAiToolContext(
        db=db,
        apex_domain_id=1,
        apex_hostname="example.com",
        storage=storage,
    )

    samples = _apex_html_samples(
        context,
        5,
        capture_ids=[
            capture_ids[2],
            capture_ids[5],
            capture_ids[3],
            capture_ids[1],
            capture_ids[4],
        ],
    )

    assert [sample["capture_id"] for sample in samples] == [
        capture_ids[2],
        capture_ids[1],
    ]
    assert "二番" in str(samples[0]["html"])
    assert write_capture_candidates(context, limit=2) == [
        {
            "capture_id": capture_ids[2],
            "url": "https://example.com/second",
        },
        {
            "capture_id": capture_ids[1],
            "url": "https://example.com/first",
        },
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


def test_capture_candidates_accept_the_canonical_zero_capture_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tools_module,
        "_write_capture_samples",
        lambda _context, *, limit: [
            {
                "capture_id": 0,
                "url": "https://example.test/",
                "html": "<main>empty-id capture</main>",
            }
        ][:limit],
    )

    assert write_capture_candidates(None, limit=1) == [
        {"capture_id": 0, "url": "https://example.test/"}
    ]


def test_host_issued_cross_origin_live_capture_authorizes_its_artifact(
    db: Session,
) -> None:
    _payloads, capture_ids, artifact_ids = _seed_evidence(db)
    context = SimpleNamespace(db=db, apex_domain_id=1)

    live_artifact_id = artifact_ids[4]
    assert _artifact_belongs_to_context(context, live_artifact_id)
    apex = db.get(ApexDomain, 1)
    assert apex is not None
    apex.notes_json = {"site_ai_live_capture_ids": [capture_ids[2]]}
    db.flush()
    assert not _artifact_belongs_to_context(context, live_artifact_id)


@pytest.mark.parametrize("apex_domain_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_artifact_authorization_accepts_every_signed_int32_apex_identity(
    apex_domain_id: int,
) -> None:
    class EmptyQuery:
        def join(self, *_args: object, **_kwargs: object) -> "EmptyQuery":
            return self

        def filter(self, *_args: object, **_kwargs: object) -> "EmptyQuery":
            return self

        def order_by(self, *_args: object, **_kwargs: object) -> "EmptyQuery":
            return self

        def limit(self, *_args: object, **_kwargs: object) -> "EmptyQuery":
            return self

        def all(self) -> list[object]:
            return []

        def one_or_none(self) -> None:
            return None

    class EmptyDatabase:
        def __init__(self) -> None:
            self.query_count = 0

        def query(self, *_args: object, **_kwargs: object) -> EmptyQuery:
            self.query_count += 1
            return EmptyQuery()

    database = EmptyDatabase()
    context = SimpleNamespace(db=database, apex_domain_id=apex_domain_id)

    assert not _artifact_belongs_to_context(context, 0)
    assert database.query_count == 3
