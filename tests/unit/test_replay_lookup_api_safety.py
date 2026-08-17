from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from webarchiver.api.routes_captures import _capture_payload, get_capture
from webarchiver.application.capture_replay_interpretation import (
    MAX_DEPENDENCY_QA_ENTRIES,
    MAX_DEPENDENCY_QA_IDENTITIES,
    _dependency_qa,
)
from webarchiver.capture_identity import pack_capture_id
from webarchiver.replay.capture_lookup import ReplayGraphError, ReplayStorageError
from webarchiver.time import PROJECT_EPOCH_UTC, unix_seconds


def test_get_capture_rejects_unknown_kind_without_querying_post_captures() -> None:
    db = MagicMock()

    with pytest.raises(Exception) as exc_info:
        get_capture("delete", 7, db=db)

    assert getattr(exc_info.value, "status_code") == 400
    assert getattr(exc_info.value, "detail") == {
        "status": "error",
        "error_kind": "validation_error",
        "reason": "unsupported_capture_kind",
        "next_action": "fix_request",
    }
    db.query.assert_not_called()


def test_capture_payload_omits_unpersisted_completion_status() -> None:
    capture_id = pack_capture_id(2_097_152, 0, 1)
    capture = SimpleNamespace(
        id=capture_id,
        url_id=3,
        final_url_override=None,
        http_status=200,
        content_type_code=2,
        artifact_id=9,
    )
    url = SimpleNamespace()

    assert _capture_payload(capture, "get", url, "https://example.com/page") == {
        "id": "9007199254740993",
        "kind": "get",
        "url_id": 3,
        "final_url": "https://example.com/page",
        "http_status": 200,
        "captured_at": unix_seconds(PROJECT_EPOCH_UTC) + 2_097_152,
        "content_type_code": 2,
        "artifact_id": "9",
    }


def test_dependency_qa_probes_only_unique_exact_get_replay_identities() -> None:
    db = MagicMock()
    probed_urls: list[str] = []

    def latest_batch(_db, urls):
        assert _db is db
        probed_urls.extend(urls)
        return {
            "https://cdn.example.com/assets/app.js": SimpleNamespace(),
        }

    with patch(
        "webarchiver.application.capture_replay_interpretation.capture_lookup.latest_get_capture_selections",
        side_effect=latest_batch,
    ) as replay_probe:
        result = _dependency_qa(
            db,
            [
                {
                    "artifact_id": 9,
                    "index": {
                        "dependencies": [
                            {
                                "resolved_url": "HTTPS://CDN.EXAMPLE.COM:443/assets/app.js",
                                "source": "html_attr:src",
                            },
                            {
                                "resolved_url": "https://cdn.example.com/assets/app.js",
                                "source": "script_literal",
                            },
                            {
                                "resolved_url": "https://cdn.example.com:8443/assets/logo.png",
                                "source": "html_attr:src",
                            },
                            {
                                "resolved_url": "https://post-only.example.com/result.json",
                                "source": "html_attr:src",
                            },
                        ]
                    },
                }
            ],
        )

    assert result["checked_dependency_count"] == 4
    assert result["archived_dependency_count"] == 2
    assert result["missing_dependency_count"] == 2
    assert [
        dependency["resolved_url"]
        for dependency in result["missing_dependencies"]
    ] == [
        "https://cdn.example.com:8443/assets/logo.png",
        "https://post-only.example.com/result.json",
    ]
    assert result["archive_lookup_scope"] == "exact_get_replay_identity"
    assert result["graph_verification_scope"] == (
        "batched_latest_capture_per_unique_dependency_identity"
    )
    assert result["dependency_entry_limit"] == MAX_DEPENDENCY_QA_ENTRIES
    assert result["dependency_identity_limit"] == MAX_DEPENDENCY_QA_IDENTITIES
    replay_probe.assert_called_once()
    assert probed_urls == [
        "https://cdn.example.com/assets/app.js",
        "https://cdn.example.com:8443/assets/logo.png",
        "https://post-only.example.com/result.json",
    ]
    db.query.assert_not_called()


def test_dependency_qa_fails_closed_on_corrupt_selected_dependency_graph() -> None:
    with patch(
        "webarchiver.application.capture_replay_interpretation.capture_lookup.latest_get_capture_selections",
        side_effect=ReplayGraphError("dependency graph is corrupt"),
    ), pytest.raises(ReplayGraphError, match="dependency graph is corrupt"):
        _dependency_qa(
            MagicMock(),
            [
                {
                    "artifact_id": 9,
                    "index": {
                        "dependencies": [
                            {
                                "resolved_url": "https://cdn.example.com/app.js",
                                "source": "html_attr:src",
                            }
                        ]
                    },
                }
            ],
        )


def test_dependency_qa_rejects_too_many_unique_identities_before_querying() -> None:
    dependencies = [
        {
            "resolved_url": f"https://asset-{index}.example.com/resource",
            "source": "html_attr:src",
        }
        for index in range(MAX_DEPENDENCY_QA_IDENTITIES + 1)
    ]
    with patch(
        "webarchiver.application.capture_replay_interpretation.capture_lookup.latest_get_capture_selections"
    ) as replay_probe, pytest.raises(
        ReplayStorageError,
        match="unique URL identities",
    ):
        _dependency_qa(
            MagicMock(),
            [{"artifact_id": 9, "index": {"dependencies": dependencies}}],
        )

    replay_probe.assert_not_called()


def test_dependency_qa_rejects_too_many_entries_before_querying() -> None:
    dependency = {
        "resolved_url": "https://cdn.example.com/repeated.js",
        "source": "html_attr:src",
    }
    with patch(
        "webarchiver.application.capture_replay_interpretation.capture_lookup.latest_get_capture_selections"
    ) as replay_probe, pytest.raises(
        ReplayStorageError,
        match="entries",
    ):
        _dependency_qa(
            MagicMock(),
            [
                {
                    "artifact_id": 9,
                    "index": {
                        "dependencies": [
                            dependency
                            for _index in range(MAX_DEPENDENCY_QA_ENTRIES + 1)
                        ]
                    },
                }
            ],
        )

    replay_probe.assert_not_called()
