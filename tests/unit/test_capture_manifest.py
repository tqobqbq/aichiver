from types import SimpleNamespace
from unittest.mock import MagicMock

from webarchiver.application.capture_manifest import (
    _capture_manifest,
    _replay_qa,
    _topic_relevance_metadata,
)
from webarchiver.application.capture_replay_interpretation import (
    resolve_artifact_content_type,
)
from webarchiver.capture_identity import pack_capture_id
from webarchiver.db.models import GetUrlState
from webarchiver.time import PROJECT_EPOCH_UTC, unix_seconds


def test_capture_manifest_omits_unpersisted_trigger_and_completion_status() -> None:
    capture_id = pack_capture_id(3600, 0, 6000)
    capture = SimpleNamespace(
        id=capture_id,
        url_id=3,
        final_url_override=None,
        http_status=200,
        content_type_code=2,
    )

    assert _capture_manifest(
        capture,
        capture_kind="get",
        original_url="https://example.com/page",
        request_content_type_code=None,
    ) == {
        "id": str(capture_id),
        "kind": "get",
        "url_id": 3,
        "original_url": "https://example.com/page",
        "final_url": "https://example.com/page",
        "http_status": 200,
        "content_type_code": 2,
        "started_at": unix_seconds(PROJECT_EPOCH_UTC) + 3540,
        "finished_at": unix_seconds(PROJECT_EPOCH_UTC) + 3600,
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


def test_topic_relevance_metadata_reads_the_split_url_state() -> None:
    state = SimpleNamespace(score=80, topic_score=70, uncertainty=20)
    query = MagicMock()
    query.filter.return_value.populate_existing.return_value.one_or_none.return_value = state
    db = MagicMock()
    db.query.return_value = query

    assert _topic_relevance_metadata(db, SimpleNamespace(id=7)) == {
        "topic_score": 70,
        "uncertainty_score": 20,
        "priority_score": 80,
        "source": "get_url_states",
    }
    db.query.assert_called_once_with(GetUrlState)


def test_manifest_and_dependency_chain_preserve_persisted_boundary_marker() -> None:
    persisted = 'text/html; charset="utf-8"; boundary'

    assert persisted == 'text/html; charset="utf-8"; boundary'
    assert resolve_artifact_content_type(
        artifact={"role": "response", "storage_path": "artifact-pack://1/0/1"},
        capture={"content_type": persisted},
    ) == 'text/html; charset="utf-8"; boundary'
