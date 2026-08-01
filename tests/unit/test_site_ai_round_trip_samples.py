from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import CaptureStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    ContentTypeCode,
    CrawlerScript,
    FullDomain,
    GetCapture,
    GetUrl,
    SchemeCode,
)
from webarchiver.db.session import Base
from webarchiver.site_ai.round_trip_samples import (
    historical_html_samples_for_apex,
    preferred_round_trip_capture_ids,
)


def test_preferred_capture_ids_are_round_robin_across_live_checks() -> None:
    checks = [
        SimpleNamespace(source_capture_ids=[1, 11, 12]),
        {"source_capture_ids": [2, 21]},
        SimpleNamespace(source_capture_ids=[3]),
    ]

    assert preferred_round_trip_capture_ids(checks) == (1, 2, 3, 11, 21, 12)
    assert preferred_round_trip_capture_ids(checks, limit=4) == (1, 2, 3, 11)


def test_historical_samples_prioritize_late_declared_capture_before_prefix_limit() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, future=True)
    payloads: dict[str, bytes] = {}

    with factory() as db:
        db.add_all(
            [
                ApexDomain(id=1, apex_hostname="example.test"),
                FullDomain(id=1, apex_domain_id=1, subdomain=None),
                SchemeCode(id=1, name="https"),
                ContentTypeCode(id=1, name="text/html; charset=utf-8"),
                CrawlerScript(id=1, script_path="/test/0.py"),
            ]
        )
        for capture_id in range(1, 13):
            html = f"<main><h1>capture-{capture_id}</h1></main>".encode()
            artifact_file = ArtifactFile(written_bytes=len(html))
            db.add(artifact_file)
            db.flush()
            artifact = Artifact(
                file_id=artifact_file.id,
                offset=0,
                size_bytes=len(html),
                content_hash=f"{capture_id:032x}",
            )
            db.add(artifact)
            db.flush()
            payloads[artifact.storage_path] = html
            url = GetUrl(
                id=capture_id,
                full_domain_id=1,
                scheme_code=1,
                path=f"/items/{capture_id}",
                original_url=f"https://example.test/items/{capture_id}",
            )
            db.add(url)
            db.add(
                GetCapture(
                    id=capture_id,
                    url_id=capture_id,
                    script_id=1,
                    artifact_id=artifact.id,
                    status=CaptureStatus.COMPLETED,
                    http_status=200,
                    content_type_code=1,
                    final_url=url.original_url,
                )
            )
        db.commit()

        storage = SimpleNamespace(get_bytes=lambda path: payloads[path])
        samples = historical_html_samples_for_apex(
            db,
            apex_domain_id=1,
            storage_factory=lambda: storage,
            limit=10,
            preferred_capture_ids=(12,),
        )
        all_declared = historical_html_samples_for_apex(
            db,
            apex_domain_id=1,
            storage_factory=lambda: storage,
            limit=10,
            preferred_capture_ids=tuple(range(1, 13)),
        )

    assert [sample["capture_id"] for sample in samples] == [
        12,
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
    ]
    assert [sample["capture_id"] for sample in all_declared] == list(range(1, 13))
