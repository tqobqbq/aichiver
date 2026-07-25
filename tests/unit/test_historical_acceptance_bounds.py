from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import xxhash
from sqlalchemy import create_engine, event, insert
from sqlalchemy.orm import sessionmaker

from webarchiver.db.enums import ScriptStatus
from webarchiver.db.models import (
    ApexDomain,
    Artifact,
    ArtifactFile,
    CrawlerScript,
    SiteAiPackage,
    SiteAiRecordView,
)
from webarchiver.db.session import Base
from webarchiver.site_ai import historical_acceptance as historical
from webarchiver.site_ai.artifact_refs import (
    MAX_SOURCE_CAPTURE_CONTENT_TYPE_BYTES,
    source_capture_artifact_ref,
    source_capture_artifact_ref_from_record,
)
from webarchiver.site_ai.contracts import SiteAiPackageManifest
from webarchiver.site_ai.package_paths import site_package_dir
from webarchiver.site_ai.runtime_assertions import SiteAiAssertionError


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, future=True)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _artifact(db, payload: bytes) -> Artifact:
    artifact_file = ArtifactFile(written_bytes=len(payload))
    db.add(artifact_file)
    db.flush()
    artifact = Artifact(
        file_id=artifact_file.id,
        offset=0,
        size_bytes=len(payload),
        content_hash=xxhash.xxh3_128_hexdigest(payload),
    )
    db.add(artifact)
    db.flush()
    return artifact


def _source_record(
    artifact_id: int,
    *,
    content_type: str = "text/html; charset=utf-8",
) -> dict[str, object]:
    return {
        "artifact_refs": {
            "source_capture": source_capture_artifact_ref(
                artifact_id=artifact_id,
                capture_kind="get",
                content_type=content_type,
            ).to_json()
        }
    }


def _table_selects(statements: list[str], table: str) -> list[str]:
    needle = f" from {table} "
    return [
        statement
        for statement in statements
        if needle in f" {' '.join(statement.lower().split())} "
    ]


def test_source_capture_content_type_has_a_utf8_byte_limit() -> None:
    assert MAX_SOURCE_CAPTURE_CONTENT_TYPE_BYTES == 512
    oversized = "é" * 257

    with pytest.raises(ValueError, match="byte limit"):
        source_capture_artifact_ref(
            artifact_id=1,
            capture_kind="get",
            content_type=oversized,
        )

    with pytest.raises(ValueError, match="invalid content_type"):
        source_capture_artifact_ref_from_record(
            {
                "artifact_refs": {
                    "source_capture": {
                        "artifact_id": 1,
                        "capture_kind": "get",
                        "content_type": oversized,
                        "kind": "site_ai_source_capture",
                    }
                }
            }
        )


def test_historical_acceptance_rejects_the_4097th_record_before_reextract(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    assert historical.MAX_HISTORICAL_ACCEPTANCE_RECORDS == 4096
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(
        "webarchiver.site_ai.package_paths.get_script_root",
        lambda: scripts_root,
    )
    apex = ApexDomain(apex_hostname="example.com", status="active", route_script_id=0)
    crawler = CrawlerScript(
        script_path=str(tmp_path / "pending.py"),
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    db.add_all([apex, crawler])
    db.flush()
    apex.route_script_id = crawler.id
    previous_dir = site_package_dir(crawler.id)
    previous_dir.mkdir(parents=True)
    crawler.script_path = str(previous_dir / "0.py")
    (previous_dir / "0.py").write_text("# previous\n", encoding="utf-8")
    (previous_dir / "0.codec.html").write_text("<main></main>\n", encoding="utf-8")
    previous_manifest = SiteAiPackageManifest(
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        script_id=crawler.id,
        crawlers=[
            {"script_id": crawler.id, "script": "0.py", "codec": "0.codec.html"}
        ],
    ).model_dump(mode="json", exclude_none=True)
    (previous_dir / "manifest.json").write_text(
        json.dumps(previous_manifest),
        encoding="utf-8",
    )
    candidate_dir = tmp_path / "candidate"
    candidate_dir.mkdir()
    candidate_manifest = SiteAiPackageManifest(
        apex_hostname=apex.apex_hostname,
        apex_domain_id=apex.id,
        script_id=crawler.id,
    ).model_dump(mode="json", exclude_none=True)
    (candidate_dir / "manifest.json").write_text(
        json.dumps(candidate_manifest),
        encoding="utf-8",
    )
    previous = SiteAiPackage(
        apex_domain_id=apex.id,
        apex_hostname="example.com",
        script_id=crawler.id,
        package_path=str(previous_dir),
        status="approved",
        manifest_json=previous_manifest,
    )
    candidate = SiteAiPackage(
        apex_domain_id=apex.id,
        apex_hostname="example.com",
        script_id=crawler.id,
        package_path=str(candidate_dir),
        status="candidate",
        manifest_json=candidate_manifest,
    )
    db.add_all([previous, candidate])
    db.flush()
    db.execute(
        insert(SiteAiRecordView),
        [
            {
                "apex_domain_id": apex.id,
                "site_package_id": previous.id,
                    "script_id": crawler.id,
                "source_url": f"https://example.com/{index}",
                "record_key": str(index),
                "record_type": "article",
                "stage": "production",
                "staging_run_id": "",
                "record_json": {"source_url": f"https://example.com/{index}"},
            }
            for index in range(historical.MAX_HISTORICAL_ACCEPTANCE_RECORDS + 1)
        ],
    )
    db.commit()
    monkeypatch.setattr(
        historical,
        "candidate_reextract_payloads",
        lambda *_args, **_kwargs: pytest.fail(
            "record bound must reject before reextract"
        ),
    )

    with pytest.raises(SiteAiAssertionError) as exc:
        historical.assert_historical_acceptance(db, package=candidate)

    assert exc.value.failure_kind == "historical_acceptance_fail"
    assert exc.value.evidence["record_count_limit"] == 4096


def test_candidate_reextract_batches_artifacts_and_caches_verified_html_and_codec(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    raw = b"<main><h1>Title</h1></main>"
    artifact = _artifact(db, raw)
    package_dir = tmp_path / "candidate"
    package_dir.mkdir()
    (package_dir / "router.py").write_text("# loaded by test double\n", encoding="utf-8")
    package = SimpleNamespace(id=41, package_path=str(package_dir))
    rows = [
        SimpleNamespace(
            id=index,
            source_url=f"https://example.com/{index}",
            record_json=_source_record(
                artifact.id,
                content_type=(
                    "application/xhtml+xml"
                    if index == 3
                    else "text/html; charset=utf-8"
                ),
            ),
        )
        for index in (1, 2, 3)
    ]
    storage_reads: list[str] = []
    decode_calls: list[tuple[bytes, str]] = []
    codec_loads: list[str] = []
    statements: list[str] = []

    class Storage:
        def get_bytes(self, key: str) -> bytes:
            storage_reads.append(key)
            return raw

    class Result:
        status = "ok"
        extracted = {"title": "Title"}
        quality: dict[str, object] = {}
        residual_breakdown: dict[str, object] = {}
        drift: list[object] = []

    def decode(payload: bytes, *, content_type: str):
        decode_calls.append((payload, content_type))
        return payload.decode(), True, None

    def load_codec(_package_dir, *, script_path):
        codec_loads.append(script_path)
        return SimpleNamespace(meta={"record_schema": {}})

    def capture_sql(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    monkeypatch.setattr(historical, "build_artifact_storage", lambda: Storage())
    monkeypatch.setattr(
        "webarchiver.script_runtime.loader.load_script_module",
        lambda _path: SimpleNamespace(route_url=lambda _url: "0.py"),
    )
    monkeypatch.setattr("webarchiver.site_ai.codec_loader.load_codec", load_codec)
    monkeypatch.setattr(
        "webarchiver.site_ai.template_tree.assert_extract",
        lambda *_args: Result(),
    )
    monkeypatch.setattr(
        "webarchiver.replay.render_interpretation._decode_with_charset_detection",
        decode,
    )
    # Duplicate references cost one immutable Artifact read, not one budget
    # charge per record.
    monkeypatch.setattr(historical, "MAX_HISTORICAL_ARTIFACT_TOTAL_BYTES", len(raw))
    event.listen(db.get_bind(), "before_cursor_execute", capture_sql)
    try:
        payloads = historical.candidate_reextract_payloads(
            db,
            package=package,
            historical_rows=rows,
        )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_sql)

    assert len(payloads) == 3
    assert len(_table_selects(statements, "artifacts")) == 1
    assert storage_reads == [artifact.storage_path]
    assert decode_calls == [
        (raw, "application/xhtml+xml"),
        (raw, "text/html; charset=utf-8"),
    ]
    assert len(codec_loads) == 1
    assert codec_loads[0].endswith("/0.py")


@pytest.mark.parametrize(
    "corruption",
    ["size", "hash"],
)
def test_candidate_reextract_rejects_size_or_hash_mismatch_before_decode(
    db,
    monkeypatch,
    corruption: str,
) -> None:
    raw = b"<main><h1>Title</h1></main>"
    stored_bytes = raw[:-1] if corruption == "size" else raw[:-1] + b"X"
    artifact = _artifact(db, raw)
    row = SimpleNamespace(
        id=1,
        source_url="https://example.com/a",
        record_json=_source_record(artifact.id),
    )
    monkeypatch.setattr(
        historical,
        "build_artifact_storage",
        lambda: SimpleNamespace(get_bytes=lambda _key: stored_bytes),
    )
    monkeypatch.setattr(
        "webarchiver.replay.render_interpretation._decode_with_charset_detection",
        lambda *_args, **_kwargs: pytest.fail("corrupt bytes must not be decoded"),
    )

    with pytest.raises(SiteAiAssertionError) as exc:
        historical.candidate_reextract_payloads(
            db,
            package=SimpleNamespace(id=41, package_path="/tmp/candidate"),
            historical_rows=[row],
        )

    assert exc.value.failure_kind == "historical_acceptance_fail"
    assert "integrity" in str(exc.value)
    assert exc.value.evidence["artifact_id"] == artifact.id


def test_candidate_reextract_rejects_negative_size_before_storage_io(
    db,
    monkeypatch,
) -> None:
    artifact = _artifact(db, b"<main>raw</main>")
    artifact.size_bytes = -1
    db.flush()
    row = SimpleNamespace(
        id=1,
        source_url="https://example.com/a",
        record_json=_source_record(artifact.id),
    )
    monkeypatch.setattr(
        historical,
        "build_artifact_storage",
        lambda: pytest.fail("invalid size must reject before storage construction"),
    )

    with pytest.raises(SiteAiAssertionError) as exc:
        historical.candidate_reextract_payloads(
            db,
            package=SimpleNamespace(id=41, package_path="/tmp/candidate"),
            historical_rows=[row],
        )

    assert exc.value.evidence["status"] == "invalid_artifact_size"


def test_candidate_reextract_bounds_content_type_variants_before_storage_io(
    db,
    monkeypatch,
) -> None:
    artifact = _artifact(db, b"<main>raw</main>")
    rows = [
        SimpleNamespace(
            id=index,
            source_url=f"https://example.com/{index}",
            record_json=_source_record(
                artifact.id,
                content_type=f"text/html; variant={index}",
            ),
        )
        for index in range(
            historical.MAX_HISTORICAL_CONTENT_TYPE_VARIANTS_PER_ARTIFACT + 1
        )
    ]
    monkeypatch.setattr(
        historical,
        "build_artifact_storage",
        lambda: pytest.fail("variant limit must reject before storage construction"),
    )

    with pytest.raises(SiteAiAssertionError) as exc:
        historical.candidate_reextract_payloads(
            db,
            package=SimpleNamespace(id=41, package_path="/tmp/candidate"),
            historical_rows=rows,
        )

    assert exc.value.evidence["status"] == "content_type_variant_limit"
    assert exc.value.evidence["content_type_variant_limit"] == 8


def test_candidate_reextract_bounds_decoded_html_cache(
    db,
    monkeypatch,
) -> None:
    raw = b"x"
    artifact = _artifact(db, raw)
    row = SimpleNamespace(
        id=1,
        source_url="https://example.com/a",
        record_json=_source_record(artifact.id),
    )
    monkeypatch.setattr(
        historical,
        "build_artifact_storage",
        lambda: SimpleNamespace(get_bytes=lambda _key: raw),
    )
    monkeypatch.setattr(
        historical,
        "MAX_HISTORICAL_DECODED_HTML_BYTES",
        4,
    )
    monkeypatch.setattr(
        "webarchiver.replay.render_interpretation._decode_with_charset_detection",
        lambda *_args, **_kwargs: ("ééé", True, None),
    )

    with pytest.raises(SiteAiAssertionError) as exc:
        historical.candidate_reextract_payloads(
            db,
            package=SimpleNamespace(id=41, package_path="/tmp/candidate"),
            historical_rows=[row],
        )

    assert exc.value.evidence["status"] == "decoded_html_cache_limit"
    assert exc.value.evidence["decoded_html_bytes_limit"] == 4


@pytest.mark.parametrize(
    ("record_json", "missing", "invalid"),
    [
        (
            {
                "source_capture_id": 5,
                "artifact_refs": {"useful_payload": {"artifact_id": 7}},
            },
            1,
            0,
        ),
        (
            {
                "artifact_refs": {
                    "source_capture": {
                        "artifact_id": 7,
                        "capture_kind": "get",
                        "content_type": "text/html",
                        "kind": "site_ai_useful_artifact",
                    },
                    "useful_payload": {"artifact_id": 7},
                }
            },
            0,
            1,
        ),
    ],
)
def test_candidate_reextract_never_guesses_raw_html_from_useful_payload(
    db,
    record_json: dict[str, object],
    missing: int,
    invalid: int,
) -> None:
    row = SimpleNamespace(id=9, source_url="https://example.com/a", record_json=record_json)

    with pytest.raises(SiteAiAssertionError) as exc:
        historical.candidate_reextract_payloads(
            db,
            package=SimpleNamespace(id=41, package_path="/tmp/candidate"),
            historical_rows=[row],
        )

    assert exc.value.evidence["missing_source_capture_ref_count"] == missing
    assert exc.value.evidence["invalid_source_capture_ref_count"] == invalid


def test_candidate_reextract_queries_all_artifacts_once_and_rejects_missing(
    db,
) -> None:
    artifact = _artifact(db, b"<main>present</main>")
    missing_id = artifact.id + 10_000
    rows = [
        SimpleNamespace(
            id=1,
            source_url="https://example.com/a",
            record_json=_source_record(artifact.id),
        ),
        SimpleNamespace(
            id=2,
            source_url="https://example.com/b",
            record_json=_source_record(missing_id),
        ),
    ]
    statements: list[str] = []

    def capture_sql(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    event.listen(db.get_bind(), "before_cursor_execute", capture_sql)
    try:
        with pytest.raises(SiteAiAssertionError) as exc:
            historical.candidate_reextract_payloads(
                db,
                package=SimpleNamespace(id=41, package_path="/tmp/candidate"),
                historical_rows=rows,
            )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_sql)

    assert exc.value.evidence["artifact_id"] == missing_id
    assert exc.value.evidence["missing_artifact_count"] == 1
    assert len(_table_selects(statements, "artifacts")) == 1


def test_historical_codec_metadata_batches_scripts_and_loads_each_codec_once(
    db,
    tmp_path,
    monkeypatch,
) -> None:
    first = CrawlerScript(
        script_path=str(tmp_path / "0.py"),
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    second = CrawlerScript(
        script_path=str(tmp_path / "1.py"),
        status=ScriptStatus.ACTIVE,
        is_active=True,
    )
    db.add_all([first, second])
    db.flush()
    rows = [
        SimpleNamespace(script_id=first.id),
        SimpleNamespace(script_id=first.id),
        SimpleNamespace(script_id=second.id),
    ]
    codec_loads: list[str] = []
    statements: list[str] = []

    def load_codec(_package_dir, *, script_path):
        codec_loads.append(script_path)
        return SimpleNamespace(meta={"script_path": script_path})

    def capture_sql(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(statement)

    monkeypatch.setattr("webarchiver.site_ai.codec_loader.load_codec", load_codec)
    event.listen(db.get_bind(), "before_cursor_execute", capture_sql)
    try:
        metadata = historical.historical_codec_meta_by_script_id(
            db,
            package=SimpleNamespace(
                package_path=str(tmp_path),
                contract_json={"fallback": True},
            ),
            rows=rows,
        )
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", capture_sql)

    assert len(_table_selects(statements, "crawler_scripts")) == 1
    assert codec_loads == [first.script_path, second.script_path]
    assert metadata[first.id] == {"script_path": first.script_path}
    assert metadata[second.id] == {"script_path": second.script_path}
