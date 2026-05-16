from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.application.capture_manifest import build_capture_export_package, build_capture_manifest, build_capture_warc


def _query_returning(row):
    query = MagicMock()
    query.filter.return_value.one_or_none.return_value = row
    return query


class _ModelQuery:
    def __init__(self, *, one=None, rows=None) -> None:
        self._one = one
        self._rows = list(rows or [])

    def filter(self, *args, **kwargs) -> "_ModelQuery":
        return self

    def one_or_none(self):
        return self._one

    def all(self):
        return self._rows


class _ModelDb:
    def __init__(self, mapping: dict[type, _ModelQuery]) -> None:
        self.mapping = mapping

    def query(self, model: type) -> _ModelQuery:
        query = self.mapping.get(model)
        if query is None:
            return _ModelQuery()
        return query


def test_build_capture_manifest_returns_get_capture_evidence() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(artifact),
        _query_returning(content_type),
    ]

    result = build_capture_manifest(db, capture_kind="get", capture_id=7)

    assert result == {
        "manifest_version": "2026-05-11.1",
        "capture": {
            "id": 7,
            "kind": "get",
            "url_id": 4,
            "original_url": "https://example.com/source",
            "final_url": "https://example.com/page",
            "script_id": 3,
            "trigger_type": "seed",
            "status": "completed",
            "http_status": 200,
            "content_type_code": 12,
            "started_at": None,
            "finished_at": "2026-05-11T09:30:00+00:00",
            "used_session_reuse": False,
        },
        "artifacts": [
            {
                "role": "response",
                "table": "get_artifacts",
                "id": 99,
                "storage_path": "get-artifacts/aa/page.html",
                "content_hash": "a" * 64,
                "size_bytes": 1234,
                "content_type_code": 12,
            }
        ],
        "replay": {
            "render_url": "/api/captures/get/7/render",
            "replay_ready": True,
            "missing_artifacts": [],
        },
        "replay_qa": {
            "qa_version": "2026-05-12.1",
            "status": "passed",
            "checks": {
                "response_artifact_present": True,
                "required_artifacts_present": True,
                "artifact_hashes_present": True,
                "artifact_sizes_present": True,
                "render_url_present": True,
                "capture_completed": True,
            },
            "failures": [],
        },
    }


def test_build_capture_export_package_wraps_manifest_with_file_inventory() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(artifact),
        _query_returning(content_type),
    ]

    result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["package_kind"] == "capture_export"
    assert result["package_version"] == "2026-05-12.2"
    assert result["entrypoints"] == {
        "manifest_url": "/api/captures/get/7/manifest",
        "render_url": "/api/captures/get/7/render",
    }
    assert result["replay_ready"] is True
    assert result["replay_qa"] == result["manifest"]["replay_qa"]
    assert result["manifest"]["capture"]["id"] == 7
    assert result["files"] == [
        {
            "role": "response",
            "table": "get_artifacts",
            "artifact_id": 99,
            "storage_path": "get-artifacts/aa/page.html",
            "content_hash": "a" * 64,
            "size_bytes": 1234,
            "content_type_code": 12,
        }
    ]
    assert result["portable_formats"] == {
        "warc": {
            "status": "descriptor_ready",
            "profile": "warc-1.1-record-descriptor",
            "records": [
                {
                    "warc_type": "response",
                    "target_uri": "https://example.com/page",
                    "artifact_role": "response",
                    "artifact_table": "get_artifacts",
                    "artifact_id": 99,
                    "storage_path": "get-artifacts/aa/page.html",
                    "content_hash": "a" * 64,
                    "size_bytes": 1234,
                    "content_type_code": 12,
                }
            ],
            "missing": [],
        },
        "wacz": {
            "status": "not_packaged",
            "reason": "wacz_zip_not_generated",
            "inputs": ["manifest", "files", "warc.records"],
        },
    }


def test_build_capture_export_package_includes_response_dependency_index_for_html_artifact() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/path/page.html",
        session_credential_id=None,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture]),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><head><link href="/app.css"></head><body><img src="img/logo.png"></body></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["replay_interpretation"]["dependency_indexes"] == [
        {
            "artifact_role": "response",
            "artifact_table": "get_artifacts",
            "artifact_id": 99,
            "storage_path": "get-artifacts/aa/page.html",
            "index": {
                "dependency_index_version": "2026-05-16.1",
                "base_url": "https://example.com/path/page.html",
                "content_type": "text/html",
                "rewrite_decision": {
                    "mode": "html",
                    "should_rewrite": True,
                    "reason": "content_type_html",
                },
                "dependencies": [
                    {
                        "source": "html_attr:href",
                        "original": "/app.css",
                        "resolved_url": "https://example.com/app.css",
                    },
                    {
                        "source": "html_attr:src",
                        "original": "img/logo.png",
                        "resolved_url": "https://example.com/path/img/logo.png",
                    },
                ],
            },
        }
    ]
    storage.get_bytes.assert_called_once_with("get-artifacts/aa/page.html")


def test_build_capture_export_package_uses_content_type_code_before_storage_path_suffix() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=None,
        final_url="https://example.com/path/page",
        session_credential_id=None,
        started_at=None,
        finished_at=None,
        is_deleted=False,
        response_headers_json=None,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/opaque.bin",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html; charset=utf-8")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(one=capture, rows=[capture]),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><body><script src="/app.js"></script></body></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    index = result["replay_interpretation"]["dependency_indexes"][0]["index"]
    assert index["content_type"] == "text/html"
    assert index["rewrite_decision"]["mode"] == "html"
    assert index["dependencies"] == [
        {
            "source": "html_attr:src",
            "original": "/app.js",
            "resolved_url": "https://example.com/app.js",
        }
    ]


def test_build_capture_export_package_reports_missing_dependency_qa() -> None:
    from webarchiver.db.models import ContentTypeCode, GetArtifact, GetCapture, PostCapture, Url

    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=None,
        final_url="https://example.com/path/page.html",
        session_credential_id=None,
        started_at=None,
        finished_at=None,
        is_deleted=False,
        response_headers_json=None,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=1234,
        content_type_code=12,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=12, name="text/html")
    db = _ModelDb(
        {
            GetCapture: _ModelQuery(
                one=capture,
                rows=[
                    capture,
                    SimpleNamespace(final_url="https://example.com/app.css"),
                ],
            ),
            Url: _ModelQuery(one=url),
            GetArtifact: _ModelQuery(one=artifact),
            PostCapture: _ModelQuery(rows=[]),
            ContentTypeCode: _ModelQuery(one=content_type),
        }
    )
    storage = MagicMock()
    storage.get_bytes.return_value = b'<html><head><link href="/app.css"><script src="/missing.js"></script></head></html>'

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_export_package(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result["replay_interpretation"]["dependency_qa"] == {
        "status": "failed",
        "checked_dependency_count": 2,
        "archived_dependency_count": 1,
        "missing_dependency_count": 1,
        "missing_dependencies": [
            {
                "resolved_url": "https://example.com/missing.js",
                "source": "html_attr:src",
                "artifact_id": 99,
            }
        ],
    }


def test_build_capture_manifest_returns_post_request_and_response_artifacts() -> None:
    capture = SimpleNamespace(
        id=8,
        url_id=5,
        script_id=4,
        request_artifact_id=11,
        response_artifact_id=12,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="completed"),
        http_status=201,
        content_type_code=13,
        final_url="https://example.com/post",
        session_credential_id=77,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=5, original_url="https://example.com/form")
    request_artifact = SimpleNamespace(
        id=11,
        storage_path="post-artifacts/request.json",
        content_hash="b" * 64,
        size_bytes=200,
        content_type_code=None,
        is_deleted=False,
    )
    response_artifact = SimpleNamespace(
        id=12,
        storage_path="get-artifacts/response.html",
        content_hash="c" * 64,
        size_bytes=300,
        content_type_code=13,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=13, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(request_artifact),
        _query_returning(response_artifact),
        _query_returning(content_type),
    ]

    result = build_capture_manifest(db, capture_kind="post", capture_id=8)

    assert result["capture"]["used_session_reuse"] is True
    assert result["artifacts"] == [
        {
            "role": "request",
            "table": "post_artifacts",
            "id": 11,
            "storage_path": "post-artifacts/request.json",
            "content_hash": "b" * 64,
            "size_bytes": 200,
            "content_type_code": None,
        },
        {
            "role": "response",
            "table": "get_artifacts",
            "id": 12,
            "storage_path": "get-artifacts/response.html",
            "content_hash": "c" * 64,
            "size_bytes": 300,
            "content_type_code": 13,
        },
    ]
    assert result["replay"] == {
        "render_url": "/api/captures/post/8/render",
        "replay_ready": True,
        "missing_artifacts": [],
    }
    assert result["replay_qa"] == {
        "qa_version": "2026-05-12.1",
        "status": "passed",
        "checks": {
            "response_artifact_present": True,
            "required_artifacts_present": True,
            "artifact_hashes_present": True,
            "artifact_sizes_present": True,
            "render_url_present": True,
            "capture_completed": True,
        },
        "failures": [],
    }


def test_build_capture_export_package_describes_post_request_and_response_warc_records() -> None:
    capture = SimpleNamespace(
        id=8,
        url_id=5,
        script_id=4,
        request_artifact_id=11,
        response_artifact_id=12,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="completed"),
        http_status=201,
        content_type_code=13,
        final_url="https://example.com/post",
        session_credential_id=77,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=5, original_url="https://example.com/form")
    request_artifact = SimpleNamespace(
        id=11,
        storage_path="post-artifacts/request.json",
        content_hash="b" * 64,
        size_bytes=200,
        content_type_code=None,
        is_deleted=False,
    )
    response_artifact = SimpleNamespace(
        id=12,
        storage_path="get-artifacts/response.html",
        content_hash="c" * 64,
        size_bytes=300,
        content_type_code=13,
        is_deleted=False,
    )
    content_type = SimpleNamespace(id=13, name="text/html")
    db = MagicMock()
    db.query.side_effect = [
        _query_returning(capture),
        _query_returning(url),
        _query_returning(request_artifact),
        _query_returning(response_artifact),
        _query_returning(content_type),
    ]

    result = build_capture_export_package(db, capture_kind="post", capture_id=8)

    assert result is not None
    assert result["portable_formats"]["warc"]["records"] == [
        {
            "warc_type": "request",
            "target_uri": "https://example.com/form",
            "artifact_role": "request",
            "artifact_table": "post_artifacts",
            "artifact_id": 11,
            "storage_path": "post-artifacts/request.json",
            "content_hash": "b" * 64,
            "size_bytes": 200,
            "content_type_code": None,
        },
        {
            "warc_type": "response",
            "target_uri": "https://example.com/post",
            "artifact_role": "response",
            "artifact_table": "get_artifacts",
            "artifact_id": 12,
            "storage_path": "get-artifacts/response.html",
            "content_hash": "c" * 64,
            "size_bytes": 300,
            "content_type_code": 13,
        },
    ]


def test_build_capture_warc_serializes_stored_get_response_artifact() -> None:
    finished_at = datetime(2026, 5, 11, 9, 30, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=4,
        script_id=3,
        artifact_id=99,
        trigger_type=SimpleNamespace(value="seed"),
        status=SimpleNamespace(value="completed"),
        http_status=200,
        content_type_code=12,
        final_url="https://example.com/page",
        session_credential_id=None,
        started_at=None,
        finished_at=finished_at,
        is_deleted=False,
    )
    url = SimpleNamespace(id=4, original_url="https://example.com/source")
    artifact = SimpleNamespace(
        id=99,
        storage_path="get-artifacts/aa/page.html",
        content_hash="a" * 64,
        size_bytes=37,
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact)]
    storage = MagicMock()
    storage.get_bytes.return_value = b"<html><body>archived</body></html>"

    with patch("webarchiver.application.capture_manifest.build_artifact_storage", return_value=storage):
        result = build_capture_warc(db, capture_kind="get", capture_id=7)

    assert result is not None
    assert result.startswith(b"WARC/1.1\r\n")
    assert b"WARC-Type: response\r\n" in result
    assert b"WARC-Target-URI: https://example.com/page\r\n" in result
    assert b"WARC-Payload-Digest: sha256:" + b"a" * 64 + b"\r\n" in result
    assert b"\r\n\r\n<html><body>archived</body></html>\r\n\r\n" in result
    storage.get_bytes.assert_called_once_with("get-artifacts/aa/page.html")


def test_build_capture_manifest_marks_replay_qa_failed_for_incomplete_evidence() -> None:
    capture = SimpleNamespace(
        id=10,
        url_id=6,
        script_id=5,
        artifact_id=13,
        trigger_type=SimpleNamespace(value="manual"),
        status=SimpleNamespace(value="failed"),
        http_status=500,
        content_type_code=12,
        final_url="https://example.com/broken",
        session_credential_id=None,
        started_at=None,
        finished_at=None,
        is_deleted=False,
    )
    url = SimpleNamespace(id=6, original_url="https://example.com/broken")
    artifact = SimpleNamespace(
        id=13,
        storage_path="get-artifacts/broken.html",
        content_hash=None,
        size_bytes=-1,
        content_type_code=12,
        is_deleted=False,
    )
    db = MagicMock()
    db.query.side_effect = [_query_returning(capture), _query_returning(url), _query_returning(artifact)]

    result = build_capture_manifest(db, capture_kind="get", capture_id=10)

    assert result["replay"]["replay_ready"] is False
    assert result["replay_qa"] == {
        "qa_version": "2026-05-12.1",
        "status": "failed",
        "checks": {
            "response_artifact_present": True,
            "required_artifacts_present": True,
            "artifact_hashes_present": False,
            "artifact_sizes_present": False,
            "render_url_present": True,
            "capture_completed": False,
        },
        "failures": [
            "artifact_hashes_missing",
            "artifact_sizes_missing",
            "capture_not_completed",
        ],
    }
