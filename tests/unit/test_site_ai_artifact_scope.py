from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import CaptureStatus, TriggerType
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    FullDomain,
    GetCapture,
    GetUrl,
    PostCapture,
    PostUrl,
    RequestBody,
    SchemeCode,
)
from webarchiver.db.session import Base
from webarchiver.site_ai.tools import SiteAiToolContext, build_site_ai_tool_executor


class _Storage:
    def __init__(self, payloads: dict[str, bytes]) -> None:
        self.payloads = payloads
        self.keys: list[str] = []

    def get_bytes(self, key: str) -> bytes:
        self.keys.append(key)
        return self.payloads[key]


def _artifact(*, artifact_id: int, offset: int, size: int, marker: str) -> Artifact:
    return Artifact(
        id=artifact_id,
        file_id=1,
        offset=offset,
        size_bytes=size,
        content_hash=marker * 32,
    )


def test_fetch_artifact_content_requires_current_apex_response_provenance() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        session.add(ArtifactFile(id=1, written_bytes=100))
        session.add_all(
            [
                ApexDomain(id=1, apex_hostname="current.example"),
                ApexDomain(id=2, apex_hostname="other.example"),
                FullDomain(id=1, apex_domain_id=1, subdomain=None),
                FullDomain(id=2, apex_domain_id=2, subdomain=None),
                SchemeCode(id=1, name="https"),
                ContentTypeCode(id=1, name="application/json"),
                GetUrl(
                    id=1,
                    full_domain_id=1,
                    scheme_code=1,
                    path="/current",
                    original_url="https://current.example/current",
                ),
                GetUrl(
                    id=2,
                    full_domain_id=2,
                    scheme_code=1,
                    path="/other",
                    original_url="https://other.example/other",
                ),
                PostUrl(
                    id=1,
                    full_domain_id=1,
                    scheme_code=1,
                    path="/submit",
                    request_content_type_code=1,
                    original_url="https://current.example/submit",
                ),
                _artifact(artifact_id=10, offset=0, size=3, marker="a"),
                _artifact(artifact_id=11, offset=3, size=3, marker="b"),
                _artifact(artifact_id=12, offset=6, size=3, marker="c"),
                _artifact(artifact_id=13, offset=9, size=3, marker="d"),
                GetCapture(
                    id=10,
                    url_id=1,
                    script_id=1,
                    artifact_id=10,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                ),
                GetCapture(
                    id=11,
                    url_id=2,
                    script_id=1,
                    artifact_id=11,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                ),
                RequestBody(id=1, artifact_id=12, request_content_type_code=1),
                PostCapture(
                    id=12,
                    url_id=1,
                    script_id=1,
                    request_body_id=1,
                    response_artifact_id=None,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                ),
                PostCapture(
                    id=13,
                    url_id=1,
                    script_id=1,
                    request_body_id=1,
                    response_artifact_id=13,
                    status=CaptureStatus.FAILED,
                    http_status=503,
                ),
            ]
        )
        session.commit()
        storage = _Storage(
            {
                "artifact-pack://1/0/3": b"GET",
                "artifact-pack://1/9/3": b"POST",
            }
        )
        execute = build_site_ai_tool_executor(
            SiteAiToolContext(
                db=session,
                apex_domain_id=1,
                apex_hostname="current.example",
                storage=storage,
                phase="build",
            )
        )
        assert execute is not None

        assert execute(
            "fetch_artifact_content",
            {"artifact_id": 10, "content_type": "text/plain"},
        )["status"] == "ok"
        # Failed response artifacts remain useful for diagnosing a current
        # apex request and therefore remain in scope.
        assert execute(
            "fetch_artifact_content",
            {"artifact_id": 13, "content_type": "text/plain"},
        )["status"] == "ok"
        for artifact_id in (11, 12, 999):
            assert execute(
                "fetch_artifact_content",
                {"artifact_id": artifact_id, "content_type": "text/plain"},
            ) == {"status": "not_found", "artifact_id": artifact_id}
        assert storage.keys == ["artifact-pack://1/0/3", "artifact-pack://1/9/3"]
    finally:
        session.close()
        engine.dispose()


def test_fetch_artifact_content_accepts_only_host_recorded_live_capture() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        session.add_all(
            [
                ArtifactFile(id=1, written_bytes=20),
                ApexDomain(
                    id=1,
                    apex_hostname="current.example",
                    notes_json={"site_ai_live_capture_ids": [20, 21, 999]},
                ),
                ApexDomain(id=2, apex_hostname="cross-origin.example"),
                FullDomain(id=2, apex_domain_id=2, subdomain=None),
                SchemeCode(id=1, name="https"),
                _artifact(artifact_id=20, offset=0, size=4, marker="e"),
                _artifact(artifact_id=21, offset=4, size=4, marker="f"),
                GetUrl(
                    id=20,
                    full_domain_id=2,
                    scheme_code=1,
                    path="/api",
                    original_url="https://cross-origin.example/api",
                ),
                GetUrl(
                    id=21,
                    full_domain_id=2,
                    scheme_code=1,
                    path="/bad",
                    original_url="https://cross-origin.example/bad",
                ),
                GetCapture(
                    id=20,
                    url_id=20,
                    script_id=0,
                    artifact_id=20,
                    trigger_type=TriggerType.MANUAL,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                ),
                GetCapture(
                    id=21,
                    url_id=21,
                    script_id=1,
                    artifact_id=21,
                    trigger_type=TriggerType.SEED,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                ),
            ]
        )
        session.commit()
        storage = _Storage({"artifact-pack://1/0/4": b"LIVE"})
        execute = build_site_ai_tool_executor(
            SiteAiToolContext(
                db=session,
                apex_domain_id=1,
                apex_hostname="current.example",
                storage=storage,
                phase="build",
            )
        )
        assert execute is not None
        assert execute(
            "fetch_artifact_content",
            {"artifact_id": 20, "content_type": "text/plain"},
        )["status"] == "ok"
        assert execute(
            "fetch_artifact_content",
            {"artifact_id": 21, "content_type": "text/plain"},
        ) == {"status": "not_found", "artifact_id": 21}
        # A note entry with no matching live capture cannot authorize a global
        # artifact ID.
        assert execute(
            "fetch_artifact_content",
            {"artifact_id": 999, "content_type": "text/plain"},
        ) == {"status": "not_found", "artifact_id": 999}
    finally:
        session.close()
        engine.dispose()
