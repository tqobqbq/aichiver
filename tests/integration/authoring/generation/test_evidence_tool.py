"""Authoring exports retain verified Capture bytes without manual packfile reads."""
from datetime import UTC, datetime
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys

import brotli
import pytest
from sqlalchemy import select

from aichiver.archive.artifacts.local_backend import LocalArtifactStorage
from aichiver.archive.replay.capture_lookup import ReplayGraphError, ReplayStorageError
from aichiver.archive.writer import CaptureWriter
from aichiver.artifact_identity import artifact_content_key
from aichiver.db.enums import GetUrlErrorKind
from aichiver.db.models import ApexDomain, Artifact, ArtifactFile, SiteAiPackage
from aichiver.packages.context.archive import DirectArchive
from scripts import site_ai_authoring_evidence_tool as tool
from site_package_sdk import FetchRequest, FetchedResponse


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("encoding", [None, "gzip", "br"])
def test_export_verified_bytes_and_reject_corruption(postgres_session, tmp_path: Path, monkeypatch, method, encoding):
    db = postgres_session
    db.add(SiteAiPackage(id=0))
    db.flush()
    storage = LocalArtifactStorage(tmp_path / "archive", packfile_max_bytes=1 << 20)
    body = "原文\x00".encode() + b"\xff"
    if encoding == "gzip":
        body = gzip.compress(body, mtime=0)
    elif encoding == "br":
        body = brotli.compress(body)
    saved = DirectArchive(db, storage=storage).store(FetchedResponse(
        requested_url="https://evidence.example/item", request_method=method,
        request_body=b"query" if method == "POST" else None,
        request_content_type="text/plain" if method == "POST" else None,
        body=body, status_code=200, content_type="application/octet-stream",
        content_encoding=encoding,
        final_url="https://evidence.example/item",
    )).capture
    db.commit()
    monkeypatch.setenv("AICHIVER_DATABASE_URL", db.bind.url.render_as_string(hide_password=False))
    monkeypatch.setenv("AICHIVER_ARTIFACT_PACKFILE_ROOT", str(storage.packfiles))
    output = tmp_path / "body.bin"
    result = tool._export_payload(capture_kind=saved.kind, capture_id=saved.id, output=output)
    assert output.read_bytes() == body
    assert result["capture"]["http_status"] == 200
    assert result["capture"]["kind"] == saved.kind
    assert result["url"] == "https://evidence.example/item"
    expected_content_type = "application/octet-stream"
    if encoding is not None:
        expected_content_type += f'; content-encoding:"{encoding}"'
    assert result["capture"]["content_type"] == expected_content_type
    apex_id = db.scalar(select(ApexDomain.id).where(ApexDomain.apex_hostname == "evidence.example"))
    listing = tool._captures_payload(apex_domain_id=apex_id, capture_kind=saved.kind, limit=1)
    assert listing["captures"][0]["capture"]["content_type"] == expected_content_type

    for destination in ("-", "/dev/stdout"):
        completed = subprocess.run(
            [sys.executable, str(Path(tool.__file__).resolve()), "export", "--kind", saved.kind,
             "--capture-id", str(saved.id), "--output", destination],
            capture_output=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=30,
        )
        assert completed.returncode == 0, completed.stderr
        assert completed.stdout == body
        metadata = json.loads(completed.stderr)
        assert metadata == {**result, "output": "-"}

    packfile = next(storage.packfiles.glob("*.pack"))
    packfile.write_bytes(b"!" * packfile.stat().st_size)
    with pytest.raises(ReplayStorageError):
        tool._export_payload(capture_kind=saved.kind, capture_id=saved.id, output=output)
    assert output.read_bytes() == body


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_failed_attempts_keep_request_identity_absent_empty_and_partial_bodies(
    postgres_session, tmp_path: Path, monkeypatch, capsys, method,
):
    db = postgres_session
    db.add(SiteAiPackage(id=0))
    db.flush()
    storage = LocalArtifactStorage(tmp_path / "archive", packfile_max_bytes=1 << 20)
    writer = CaptureWriter(db, storage=storage)
    storage.ensure_empty_packfile()
    db.add(ArtifactFile(id=0, written_bytes=1))
    db.add(Artifact(id=0, content_key=artifact_content_key(b"")))
    db.flush()
    attempts = []
    for index, body in enumerate((None, b"", b"\x1f\x8bpartial gzip")):
        request = FetchRequest(
            "https://failed-evidence.example/item", method=method,
            body=f"query={index}".encode() if method == "POST" else b"",
            content_type="text/plain" if method == "POST" else None,
        )
        response = None if body is None else FetchedResponse(
            requested_url=request.url, request_method=method,
            request_body=request.body if method == "POST" else None,
            request_content_type=request.content_type, body=body, status_code=200,
            content_type="application/octet-stream", content_encoding="gzip",
            final_url=request.url,
        )
        saved = writer.store_failure(
            request, error_kind=GetUrlErrorKind.NETWORK_ERROR,
            error_message="response interrupted; any retained body may be incomplete", response=response,
            finished_at=datetime.now(UTC) if response is None else response.finished_at,
        ).capture
        attempts.append((saved, request, body))
    db.commit()
    monkeypatch.setenv("AICHIVER_DATABASE_URL", db.bind.url.render_as_string(hide_password=False))
    monkeypatch.setenv("AICHIVER_ARTIFACT_PACKFILE_ROOT", str(storage.packfiles))
    apex_id = db.scalar(select(ApexDomain.id).where(ApexDomain.apex_hostname == "failed-evidence.example"))

    listing = tool._captures_payload(apex_domain_id=apex_id, capture_kind="all", limit=8)
    assert listing["capture_count"] == 3
    listed = {item["capture"]["id"]: item for item in listing["captures"]}
    output = tmp_path / "body.bin"
    for saved, request, body in attempts:
        fact = listed[saved.id]
        assert fact["capture"]["error_kind"] == "network_error"
        assert "incomplete" in fact["capture"]["error_message"]
        assert fact["capture"]["body_available"] is (body is not None)
        assert fact["capture"]["http_status"] == (None if body is None else 200)
        assert fact["request"]["method"] == method
        assert fact["request"]["content_type"] == request.content_type
        request_artifact_id = fact["request"]["body_artifact_id"]
        if method == "POST":
            assert storage.get_bytes(request_artifact_id, len(request.body)) == request.body
        else:
            assert request_artifact_id is None
        output.write_bytes(b"existing output")
        result = tool._export_payload(capture_kind=saved.kind, capture_id=saved.id, output=output)
        assert {key: result[key] for key in fact} == fact
        if body is None:
            assert result["status"] == "error"
            assert result["output"] is None and result["size"] is None
            assert output.read_bytes() == b"existing output"
            assert tool.main([
                "export", "--kind", saved.kind, "--capture-id", str(saved.id), "--output", "-",
            ]) == 1
            streams = capsys.readouterr()
            assert streams.out == ""
            assert json.loads(streams.err)["capture"] == fact["capture"]
        else:
            assert result["status"] == "ok" and result["size"] == len(body)
            assert output.read_bytes() == body
            assert fact["artifact"] == {"id": fact["artifact"]["id"], "size": len(body)}

    # A missing referenced Artifact is corruption, not an absent-response fact.
    partial = listed[attempts[-1][0].id]
    db.delete(db.get(Artifact, partial["artifact"]["id"]))
    db.commit()
    with pytest.raises(ReplayGraphError):
        tool._captures_payload(apex_domain_id=apex_id, capture_kind="all", limit=8)


def test_sample_and_changes_read_limited_rows_in_a_read_only_transaction(postgres_engine, monkeypatch, capsys):
    url = postgres_engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_URL", url)

    def inspect(command, sql, *args, expected=0):
        assert tool.main([command, "--sql", sql, *args]) == expected
        return json.loads(capsys.readouterr().out)

    sample = inspect("sample", "SELECT current_setting('transaction_read_only'), repeat('x', 500), i "
                               "FROM generate_series(1, 5) i", "--limit", "1")
    assert sample["has_more"] and sample["rows"] == [["on", "x" * 160 + "…", 1]]
    query = "SELECT 1 AS entity, now() + i * interval '1 minute' AS observed_at, i AS price " \
            "FROM generate_series(1, 4) i ORDER BY i"
    summary = inspect("changes", query, "--limit", "3")
    assert summary["has_more"] and summary["pairs"] == 2 and summary["fields"]["price"]["only"] == 2
    assert inspect("changes", query, "--limit", "1")["insufficient_history"]
    assert inspect("sample", "SELECT 1 AS a, 2 AS a", expected=1)["error_type"] == "ValueError"
    values = inspect("changes", """
        SELECT 1 AS entity, i AS observed_at, data, 'NaN'::float AS reading
        FROM (VALUES (1, 'true'::jsonb), (2, '1'), (3, 'null'), (4, NULL)) t(i, data) ORDER BY i
    """)
    assert values["fields"]["data"]["only"] == 3
    assert values["fields"]["reading"]["changed"] == 0
    assert values["examples"][-1]["sample"]["data"] == ["null", None]
