from unittest.mock import ANY, MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.routes_captures import capture_dependency_index, capture_manifest, content_seen_observation_profile, execute_capture, export_capture_package, export_capture_revisit_candidate_profile, export_capture_wacz, export_capture_wacz_integrity_profile, export_capture_warc, get_capture, http_validator_coverage_profile, list_captures, payload_digest_index_key, payload_digest_index_observation_profile, payload_reuse_observation_profile, preservation_event_log_record, render_capture, system_storage_envelope_summary


def test_system_storage_envelope_summary_route_returns_aggregate_descriptor() -> None:
    expected = {"profile": "webarchiver-system-storage-envelope-summary-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_system_storage_envelope_summary",
        return_value=expected,
    ) as mock_plan:
        result = system_storage_envelope_summary(
            expected_capture_count=100_000_000_000,
            average_payload_bytes=65_536,
            revisit_skip_rate=0.70,
            chunk_dedup_ratio=0.30,
            tier_b_bytes_per_capture=8_192,
            tier_a_bytes_per_capture_addition=32_768,
            tier_l_bytes_per_capture_addition=524_288,
            tier_a_promotion_rate=0.02,
            tier_l_promotion_rate=0.001,
            wat_bytes_per_capture=8_192,
            wet_bytes_per_capture=4_096,
            derived_corpus_coverage_rate=0.05,
            baseline_extracted_bytes_per_capture=3_072,
            ai_extracted_bytes_per_capture=512,
            ai_script_coverage_rate=0.6,
        )

    assert result == expected
    mock_plan.assert_called_once()


def test_system_storage_envelope_summary_route_rejects_invalid_inputs() -> None:
    with patch(
        "webarchiver.api.routes_captures.capture_system_storage_envelope_summary",
        side_effect=ValueError("expected_capture_count must be >= 1"),
    ):
        try:
            system_storage_envelope_summary(expected_capture_count=0)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "expected_capture_count must be >= 1"
            return
    raise AssertionError("expected HTTPException")


def test_preservation_event_log_record_route_returns_removed_ledger_evidence() -> None:
    db = MagicMock()
    expected = {"profile": "premis-inspired-compact-preservation-event-log-removed-v1"}

    with patch(
        "webarchiver.api.routes_captures.record_capture_preservation_event",
        return_value=expected,
    ) as record:
        result = preservation_event_log_record(
            event_type="fixity_check",
            event_outcome="success",
            object_identifier="object-a",
            event_detail_bucket="verified",
            event_id="preservation-event:test-1",
            object_digest="a" * 64,
            payload_digest="a" * 64,
            object_size_bytes=128,
            linking_agent_identifier="agent-a",
            linking_object_identifier="capture:get:7",
            related_capture_kind="get",
            related_capture_id=7,
            artifact_kind="get",
            artifact_id=11,
            db=db,
        )

    assert result == expected
    record.assert_called_once_with(
        db,
        event_type="fixity_check",
        object_identifier="object-a",
        event_outcome="success",
        event_detail_bucket="verified",
        event_id="preservation-event:test-1",
        object_digest="a" * 64,
        payload_digest="a" * 64,
        object_size_bytes=128,
        linking_agent_identifier="agent-a",
        linking_object_identifier="capture:get:7",
        related_capture_kind="get",
        related_capture_id=7,
        artifact_kind="get",
        artifact_id=11,
    )


def test_preservation_event_log_record_route_rejects_invalid_inputs() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.record_capture_preservation_event",
        side_effect=ValueError("object_identifier is required"),
    ):
        try:
            preservation_event_log_record(event_type="fixity_check", object_identifier="", db=db)
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert getattr(exc, "detail", None) == "object_identifier is required"
            return
    raise AssertionError("expected HTTPException")


def test_payload_digest_index_key_route_returns_compact_key_descriptor() -> None:
    expected = {"profile": "warc-revisit-payload-digest-index-key-v1"}

    with patch("webarchiver.api.routes_captures.capture_payload_digest_index_key", return_value=expected) as mock_key:
        result = payload_digest_index_key(
            payload_digest="sha256:" + "a" * 64,
            content_length=65_537,
            content_type="text/html",
            shard_count=1024,
        )

    assert result == expected
    mock_key.assert_called_once_with(
        payload_digest="sha256:" + "a" * 64,
        content_length=65_537,
        content_type="text/html",
        shard_count=1024,
    )


def test_payload_digest_index_observation_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "warc-revisit-payload-digest-index-observation-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_payload_digest_index_observation_profile",
        return_value=expected,
    ) as mock_profile:
        result = payload_digest_index_observation_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_content_seen_observation_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "mercator-warc-revisit-inspired-content-seen-observation-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_content_seen_observation_profile",
        return_value=expected,
    ) as mock_profile:
        result = content_seen_observation_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_http_validator_coverage_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "norconex-nutch-inspired-capture-http-validator-coverage-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_http_validator_coverage_profile",
        return_value=expected,
    ) as mock_profile:
        result = http_validator_coverage_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_payload_reuse_observation_profile_route_returns_compact_profile() -> None:
    db = MagicMock()
    expected = {"profile": "warc-revisit-payload-reuse-observation-profile-v1"}

    with patch(
        "webarchiver.api.routes_captures.capture_payload_reuse_observation_profile",
        return_value=expected,
    ) as mock_profile:
        result = payload_reuse_observation_profile(limit=250, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, limit=250)


def test_wacz_integrity_profile_route_validates_exported_wacz_payload() -> None:
    db = MagicMock()
    expected = {"profile": "py-wacz-inspired-wacz-integrity-profile-v1"}

    with (
        patch("webarchiver.api.routes_captures.build_capture_wacz", return_value=b"wacz-bytes") as mock_build,
        patch("webarchiver.api.routes_captures.capture_wacz_integrity_profile", return_value=expected) as mock_profile,
    ):
        result = export_capture_wacz_integrity_profile("get", 7, db=db)

    assert result == expected
    mock_build.assert_called_once_with(db, capture_kind="get", capture_id=7)
    mock_profile.assert_called_once_with(b"wacz-bytes")


def test_revisit_candidate_profile_route_returns_compact_capture_profile() -> None:
    db = MagicMock()
    expected = {"profile": "warc-revisit-candidate-profile-v1"}

    with patch("webarchiver.api.routes_captures.capture_revisit_candidate_profile", return_value=expected) as mock_profile:
        result = export_capture_revisit_candidate_profile("get", 7, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, capture_kind="get", capture_id=7, limit=5)


def test_revisit_candidate_profile_route_forwards_limit() -> None:
    db = MagicMock()
    expected = {"profile": "warc-revisit-candidate-profile-v1"}

    with patch("webarchiver.api.routes_captures.capture_revisit_candidate_profile", return_value=expected) as mock_profile:
        result = export_capture_revisit_candidate_profile("get", 7, limit=11, db=db)

    assert result == expected
    mock_profile.assert_called_once_with(db, capture_kind="get", capture_id=7, limit=11)


def test_revisit_candidate_profile_route_returns_400_for_invalid_limit() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_captures.capture_revisit_candidate_profile",
        side_effect=ValueError("limit must be >= 1"),
    ):
        try:
            export_capture_revisit_candidate_profile("get", 7, limit=0, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert getattr(exc, "detail") == "limit must be >= 1"
        else:
            raise AssertionError("expected 400")


def test_revisit_candidate_profile_route_returns_404_when_capture_is_missing() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.capture_revisit_candidate_profile", return_value=None):
        try:
            export_capture_revisit_candidate_profile("get", 404, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
        else:
            raise AssertionError("expected 404")


def test_list_captures_returns_items_without_workspace_id() -> None:
    get_item = type(
        "GetCaptureRow",
        (),
        {
            "id": 1,
            "final_url": "https://example.com/get",
            "http_status": 200,
            "finished_at": None,
            "script_id": 7,
            "artifact_id": 5,
            "content_type_code": 10,
        },
    )()
    post_item = type(
        "PostCaptureRow",
        (),
        {
            "id": 2,
            "final_url": "https://example.com/post",
            "http_status": 201,
            "finished_at": None,
            "script_id": 8,
            "request_artifact_id": 6,
            "response_artifact_id": 9,
            "content_type_code": 11,
        },
    )()
    db = MagicMock()
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value.all.side_effect = [[get_item], [post_item]]

    result = list_captures(db=db)

    assert result["items"] == [
        {
            "id": 1,
            "kind": "get",
            "final_url": "https://example.com/get",
            "http_status": 200,
            "captured_at": None,
            "script_id": 7,
            "artifact_id": 5,
            "content_type_code": 10,
        },
        {
            "id": 2,
            "kind": "post",
            "final_url": "https://example.com/post",
            "http_status": 201,
            "captured_at": None,
            "script_id": 8,
            "request_artifact_id": 6,
            "response_artifact_id": 9,
            "content_type_code": 11,
        },
    ]


def test_execute_capture_calls_service_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 9}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        result = execute_capture({"url": "https://example.com"}, db=db)

    assert result == expected
    mock_capture.assert_called_once_with(db, url="https://example.com")


def test_execute_capture_passes_selected_proxy_id() -> None:
    db = MagicMock()
    expected = {"capture_id": 9}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        result = execute_capture({"url": "https://example.com", "proxy_id": 4}, db=db)

    assert result == expected
    mock_capture.assert_called_once_with(db, url="https://example.com", proxy_id=4)


def test_execute_capture_accepts_null_proxy_id_from_ui() -> None:
    client = TestClient(create_app())
    expected = {"capture_id": 9}

    with patch("webarchiver.api.routes_captures.service.capture_url", return_value=expected) as mock_capture:
        response = client.post("/api/captures/execute", json={"url": "https://example.com", "proxy_id": None})

    assert response.status_code == 200
    assert response.json() == expected
    mock_capture.assert_called_once_with(ANY, url="https://example.com")


def test_get_capture_returns_payload_without_workspace_id() -> None:
    capture = type(
        "GetCaptureRow",
        (),
        {
            "id": 7,
            "final_url": "https://example.com/get",
            "http_status": 200,
            "finished_at": None,
            "script_id": 3,
            "content_type_code": 12,
            "artifact_id": 99,
        },
    )()
    script = type("Script", (), {"script_path": "scripts/example.py"})()
    capture_query = MagicMock()
    capture_query.filter.return_value.one_or_none.return_value = capture
    script_query = MagicMock()
    script_query.filter.return_value.one_or_none.return_value = script
    db = MagicMock()
    db.query.side_effect = [capture_query, script_query]

    result = get_capture("get", 7, db=db)

    assert result == {
        "id": 7,
        "kind": "get",
        "final_url": "https://example.com/get",
        "http_status": 200,
        "captured_at": None,
        "script_id": 3,
        "script_path": "scripts/example.py",
        "used_session_reuse": False,
        "content_type_code": 12,
        "artifact_id": 99,
    }


def test_render_capture_calls_service_without_workspace_id() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.service.render_capture", return_value="<html>ok</html>") as mock_render:
        result = render_capture("get", 7, db=db)

    assert result == "<html>ok</html>"
    mock_render.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_capture_manifest_returns_page_manifest_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"capture": {"id": 7}, "artifacts": [], "replay": {"replay_ready": False}}

    with patch("webarchiver.api.routes_captures.build_capture_manifest", return_value=expected) as mock_manifest:
        result = capture_manifest("get", 7, db=db)

    assert result == expected
    mock_manifest.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_capture_dependency_index_returns_replay_interpretation_without_full_export_package() -> None:
    db = MagicMock()
    expected = {
        "capture": {"kind": "get", "id": 7},
        "dependency_indexes": [{"artifact_id": 99, "index": {"dependencies": []}}],
        "dependency_qa": {"status": "passed"},
    }

    with patch("webarchiver.api.routes_captures.build_capture_dependency_index", return_value=expected) as mock_index:
        result = capture_dependency_index("get", 7, db=db)

    assert result == expected
    mock_index.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_export_capture_package_returns_manifest_package_without_workspace_id() -> None:
    db = MagicMock()
    expected = {"package_kind": "capture_export", "manifest": {"capture": {"id": 7}}}

    with patch("webarchiver.api.routes_captures.build_capture_export_package", return_value=expected) as mock_export:
        result = export_capture_package("get", 7, db=db)

    assert result == expected
    mock_export.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_export_capture_warc_returns_warc_response() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_warc", return_value=b"WARC/1.1\r\n") as mock_export:
        result = export_capture_warc("get", 7, db=db)

    assert result.body == b"WARC/1.1\r\n"
    assert result.media_type == "application/warc"
    assert result.headers["content-disposition"] == 'attachment; filename="capture-get-7.warc"'
    mock_export.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_export_capture_wacz_returns_wacz_response() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_wacz", return_value=b"PK\x03\x04") as mock_export:
        result = export_capture_wacz("get", 7, db=db)

    assert result.body == b"PK\x03\x04"
    assert result.media_type == "application/wacz"
    assert result.headers["content-disposition"] == 'attachment; filename="capture-get-7.wacz"'
    mock_export.assert_called_once_with(db, capture_kind="get", capture_id=7)


def test_capture_manifest_returns_404_for_missing_capture() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_manifest", return_value=None):
        try:
            capture_manifest("get", 404, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "capture not found"
        else:
            raise AssertionError("expected 404")


def test_capture_dependency_index_returns_404_for_missing_capture() -> None:
    db = MagicMock()

    with patch("webarchiver.api.routes_captures.build_capture_dependency_index", return_value=None):
        try:
            capture_dependency_index("get", 404, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 404
            assert getattr(exc, "detail") == "capture not found"
        else:
            raise AssertionError("expected 404")
