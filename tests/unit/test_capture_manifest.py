from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.capture_manifest import (
    _capture_manifest,
    _lookup_content_type_name,
    _replay_qa,
)
from webarchiver.application.capture_replay_interpretation import (
    resolve_artifact_content_type,
)
from webarchiver.time import unix_seconds


def test_capture_manifest_omits_unpersisted_trigger_and_completion_status() -> None:
    started_at = datetime(2026, 8, 9, 11, 59, tzinfo=UTC)
    finished_at = datetime(2026, 8, 9, 12, tzinfo=UTC)
    capture = SimpleNamespace(
        id=7,
        url_id=3,
        final_url_override=None,
        http_status=200,
        content_type_code=2,
        started_at=started_at,
        finished_at=finished_at,
    )
    url = SimpleNamespace(original_url="https://example.com/page")

    assert _capture_manifest(capture, capture_kind="get", url=url) == {
        "id": 7,
        "kind": "get",
        "url_id": 3,
        "original_url": "https://example.com/page",
        "final_url": "https://example.com/page",
        "http_status": 200,
        "content_type_code": 2,
        "started_at": unix_seconds(started_at),
        "finished_at": unix_seconds(finished_at),
    }


def test_replay_qa_omits_tautological_capture_completion_check() -> None:
    result = _replay_qa(
        capture_kind="get",
        capture={"finished_at": 1},
        artifacts=[{"content_hash": "00", "size_bytes": 1}],
        missing_artifacts=[],
        render_url="/render/1/https://example.com/page",
    )

    assert result["checks"] == {
        "response_artifact_present": True,
        "required_artifacts_present": True,
        "artifact_hashes_present": True,
        "artifact_sizes_present": True,
        "replay_entrypoint_available": True,
    }
    assert result["status"] == "passed"


def test_manifest_and_dependency_chain_preserve_persisted_boundary_marker() -> None:
    db = MagicMock()
    db.query.return_value.filter.return_value.one_or_none.return_value = SimpleNamespace(
        name="text/html; charset=utf-8; boundary"
    )

    persisted = _lookup_content_type_name(db, 7)

    assert persisted == 'text/html; charset="utf-8"; boundary'
    assert resolve_artifact_content_type(
        artifact={"role": "response", "storage_path": "artifact-pack://1/0/1"},
        capture={"content_type": persisted},
    ) == 'text/html; charset="utf-8"; boundary'
