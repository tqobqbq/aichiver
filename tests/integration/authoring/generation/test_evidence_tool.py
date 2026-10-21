"""Authoring exports retain verified Capture bytes without manual packfile reads."""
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
from aichiver.archive.replay.capture_lookup import ReplayStorageError
from aichiver.db.models import ApexDomain, SiteAiPackage
from aichiver.packages.context.archive import DirectArchive
from scripts import site_ai_authoring_evidence_tool as tool
from site_package_sdk import FetchedResponse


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
