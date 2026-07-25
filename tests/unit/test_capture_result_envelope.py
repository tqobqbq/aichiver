from __future__ import annotations

import json

import pytest

from webarchiver.application.frontier_capture_result_evidence import (
    capture_result_evidence,
)
from webarchiver.script_runtime.result_envelope import (
    AUTO_GENERATION_RESULT_FIELDS,
    CAPTURE_RESULT_FIELDS,
    MAX_CAPTURE_RESULT_LIST_ITEMS,
    MAX_CAPTURE_RESULT_MAPPING_ITEMS,
    MAX_CAPTURE_RESULT_STRING_CHARS,
    MAX_WORKER_LOG_ITEMS,
    PAGE_QUALITY_PROFILE,
    project_auto_generation_result,
    project_capture_result,
    project_worker_logs,
)


class _NoIterationList(list):
    def __iter__(self):
        raise AssertionError("capture result summary traversed a full record/URL list")


def test_project_capture_result_keeps_only_typed_archive_and_feedback_evidence() -> None:
    result = project_capture_result(
        {
            "capture_kind": "post",
            "capture_id": 17,
            "artifact_id": 20,
            "response_artifact_id": 21,
            "request_body_id": 22,
            "request_artifact_id": 23,
            "request_content_type_code": 24,
            "url_id": 25,
            "status": "stored",
            "status_code": 201,
            "http_status": 201,
            "content_type": "text/html; charset=utf-8",
            "is_html_capture": True,
            "capture_action": "reuse",
            "reason": "fresh_capture",
            "reused": True,
            "discovered_count": 7,
            "page_topic_score": 84,
            "page_quality": {
                "profile": PAGE_QUALITY_PROFILE,
                "is_probably_readable": True,
                "template_noise_ratio": 0.125,
                "content_block_count": 6,
                "raw_readability": "not allowlisted",
            },
            "relevant_child_count": 4,
            "escalation": {
                "outcome": "challenge",
                "challenge_kind": "cloudflare",
                "replay_suppressed": True,
                "cookies": ["secret"],
            },
            "site_ai": {
                "package_id": 31,
                "stage": "production",
                "status": "approved",
                "record_view_count": 2,
                "staging_run_id": "should-still-be-bounded",
                "record_view": {"body": "secret"},
            },
            "saved_information_summary": {
                "saved_record_count": 2,
                "saved_tables": ["articles", "authors"],
                "record_identity_evidence": {"identity_digests": ["large"]},
            },
        },
        trusted_capture_kind="post",
        trusted_capture_id=17,
    )

    assert result == {
        "capture_kind": "post",
        "capture_id": 17,
        "artifact_id": 20,
        "response_artifact_id": 21,
        "request_body_id": 22,
        "request_artifact_id": 23,
        "request_content_type_code": 24,
        "url_id": 25,
        "status": "stored",
        "status_code": 201,
        "http_status": 201,
        "content_type": "text/html; charset=utf-8",
        "is_html_capture": True,
        "capture_action": "reuse",
        "reason": "fresh_capture",
        "reused": True,
        "discovered_count": 7,
        "page_topic_score": 84,
        "page_quality": {
            "profile": PAGE_QUALITY_PROFILE,
            "is_probably_readable": True,
            "template_noise_ratio": 0.125,
            "content_block_count": 6,
        },
        "relevant_child_count": 4,
        "escalation": {
            "outcome": "challenge",
            "challenge_kind": "cloudflare",
            "replay_suppressed": True,
        },
        "site_ai": {
            "package_id": 31,
            "stage": "production",
            "status": "approved",
            "record_view_count": 2,
            "staging_run_id": "should-still-be-bounded",
        },
        "saved_information_summary": {
            "capture_result_status": "stored",
            "discovered_count": 7,
        },
    }
    assert set(result) <= CAPTURE_RESULT_FIELDS


def test_project_capture_result_drops_large_content_and_never_walks_record_or_url_lists() -> None:
    records = _NoIterationList([{"body": "x"}] * 200)
    urls = _NoIterationList([f"https://example.test/{index}" for index in range(300)])
    payload = {
        "html": "<p>" + ("x" * 1_000_000) + "</p>",
        "raw_bytes": b"x" * 1_000_000,
        "dom": "<html>large DOM</html>",
        "record_view": {"html": "must not escape"},
        "saved_records": records,
        "records": records,
        "discovered_urls": urls,
        "route_discovered_urls": urls,
        "links": urls,
        "unknown": {str(index): "x" * 1000 for index in range(100)},
    }

    projected = project_capture_result(payload)

    assert projected == {
        "discovered_count": 300,
        "saved_information_summary": {
            "discovered_count": 300,
        },
    }
    serialized = json.dumps(projected)
    for forbidden in (
        "html",
        "raw_bytes",
        "dom",
        "record_view",
        "saved_records",
        "records",
        "discovered_urls",
        "route_discovered_urls",
    ):
        assert forbidden not in projected
        assert forbidden not in serialized


def test_project_capture_result_enforces_string_list_and_mapping_caps_without_fabricating_values() -> None:
    too_long = "x" * (MAX_CAPTURE_RESULT_STRING_CHARS + 1)
    tables = _NoIterationList(
        [f"table_{index}" for index in range(MAX_CAPTURE_RESULT_LIST_ITEMS + 10)]
    )
    tables[0] = too_long

    projected = project_capture_result(
        {
            "status": too_long,
            "content_type": too_long,
            "reason": too_long,
            "saved_information_summary": {"saved_tables": tables},
            "site_ai": {
                "package_id": 9,
                "stage": "staging",
                "status": too_long,
                "staging_run_id": too_long,
            },
        }
    )

    assert "status" not in projected
    assert "content_type" not in projected
    assert "reason" not in projected
    assert len(projected) <= MAX_CAPTURE_RESULT_MAPPING_ITEMS
    assert projected["site_ai"] == {"package_id": 9, "stage": "staging"}
    assert "saved_information_summary" not in projected


def test_trusted_capture_identity_atomically_overrides_or_removes_script_identity() -> None:
    spoofed = {"capture_kind": "post", "capture_id": 999, "status": "stored"}

    assert project_capture_result(spoofed) == {
        "status": "stored",
        "saved_information_summary": {"capture_result_status": "stored"},
    }

    assert project_capture_result(
        spoofed,
        trusted_capture_kind="GET",
        trusted_capture_id=41,
    ) == {
        "capture_kind": "get",
        "capture_id": 41,
        "status": "stored",
        "saved_information_summary": {"capture_result_status": "stored"},
    }
    assert project_capture_result(
        spoofed,
        trusted_capture_kind=None,
        trusted_capture_id=None,
    ) == {"status": "stored", "saved_information_summary": {"capture_result_status": "stored"}}

    with pytest.raises(TypeError, match="requires both"):
        project_capture_result(spoofed, trusted_capture_kind="get")
    with pytest.raises(ValueError, match="valid get/post pair"):
        project_capture_result(spoofed, trusted_capture_kind="get", trusted_capture_id=True)


def test_malformed_scalar_and_nested_evidence_is_omitted() -> None:
    projected = project_capture_result(
        {
            "capture_kind": "delete",
            "capture_id": True,
            "artifact_id": -1,
            "url_id": "12",
            "status_code": 99,
            "http_status": 600,
            "is_html_capture": 1,
            "capture_action": "invented",
            "reused": "yes",
            "discovered_count": -1,
            "page_topic_score": 101,
            "relevant_child_count": False,
            "page_quality": {
                "profile": "attacker-profile",
                "is_probably_readable": True,
            },
            "escalation": {"outcome": "invented", "challenge_kind": "x"},
            "site_ai": {"package_id": True, "stage": "production"},
        }
    )

    assert projected == {}


def test_page_quality_rejects_non_finite_and_out_of_range_values() -> None:
    for ratio in (float("nan"), float("inf"), -0.1, 1.1):
        projected = project_capture_result(
            {"page_quality": {"profile": PAGE_QUALITY_PROFILE, "template_noise_ratio": ratio}}
        )
        assert projected == {}


def test_frontier_evidence_is_bounded_without_reading_record_contents() -> None:
    records = _NoIterationList([{"body": "never inspect"}] * 100)
    preview = _NoIterationList(["https://example.test/1"] * 25)

    evidence = capture_result_evidence(
        {
            "page_topic_score": 75,
            "page_quality": {
                "profile": PAGE_QUALITY_PROFILE,
                "is_probably_readable": True,
                "attacker_blob": "x" * 100_000,
            },
            "escalation": {
                "outcome": "challenge",
                "challenge_kind": "cloudflare",
                "cookies": ["must-not-escape"],
            },
            "saved_records": records,
            "discovered_preview": preview,
            "saved_information_summary": {
                "saved_record_count": 100,
                "saved_tables": [
                    f"table_{index}" for index in range(MAX_CAPTURE_RESULT_LIST_ITEMS + 5)
                ],
            },
        }
    )

    assert evidence["page_quality"] == {
        "profile": PAGE_QUALITY_PROFILE,
        "is_probably_readable": True,
    }
    assert evidence["escalation"] == {
        "outcome": "challenge",
        "challenge_kind": "cloudflare",
    }
    summary = evidence["saved_information_summary"]
    assert summary["discovered_preview_count"] == 25
    assert "saved_record_count" not in summary
    assert "saved_tables" not in summary
    assert evidence["discovery_fanout_summary"]["preview_count"] == 25
    serialized = json.dumps(evidence)
    assert "never inspect" not in serialized
    assert "must-not-escape" not in serialized


def test_capture_result_projection_is_idempotent() -> None:
    projected = project_capture_result(
        {
            "status": "stored",
            "saved_information_summary": {
                "saved_tables": [
                    f"table_{index}" for index in range(MAX_CAPTURE_RESULT_LIST_ITEMS + 1)
                ],
            },
        }
    )

    assert project_capture_result(projected) == projected


def test_saved_information_is_never_inferred_from_untrusted_raw_result_shapes() -> None:
    huge = "untrusted-marker-" + ("x" * 1_000_000)
    projected = project_capture_result(
        {
            "saved_record_count": 999,
            "saved_records": _NoIterationList([{"body": huge}]),
            "records": _NoIterationList([{"body": huge}]),
            "record_view": {"body": huge},
            "saved_tables": _NoIterationList([huge]),
            "saved_information_summary": {
                "saved_record_count": 2,
                "saved_tables": _NoIterationList([huge]),
            },
        }
    )

    assert projected == {}
    assert "untrusted-marker" not in json.dumps(projected)


def test_platform_trusted_saved_record_count_overrides_script_claim_atomically() -> None:
    source = {
        "saved_information_summary": {
            "saved_record_count": 999,
            "saved_tables": ["articles"],
        }
    }

    assert project_capture_result(source, trusted_saved_record_count=3) == {
        "saved_information_summary": {
            "saved_record_count": 3,
        }
    }
    assert project_capture_result(source, trusted_saved_record_count=0) == {
        "saved_information_summary": {"saved_record_count": 0}
    }
    assert project_capture_result(source, trusted_saved_record_count=None) == {}
    with pytest.raises(ValueError, match="trusted saved record count"):
        project_capture_result(source, trusted_saved_record_count=True)


def test_auto_generation_projection_drops_mb_scale_agent_and_validation_payloads() -> None:
    huge = "generation-marker-" + ("x" * 1_000_000)
    source = {
        "status": "staging",
        "apex_domain_id": 5,
        "route_script_id": 0,
        "script_id": 7,
        "site_package_id": 8,
        "trial_run_id": 9,
        "signal": {
            "eligible": True,
            "reason": "generation_score_threshold",
            "trigger": "generation_score_threshold",
            "success_count": 11,
            "failure_count": 2,
            "generation_score": 112,
            "site_ai_generation_attempt_count": 1,
            "next_generation_score": 100,
            "route_script_id": 0,
            "raw": huge,
        },
        "agent": {"turns": [{"final": huge}]},
        "validation": {"html": huge},
        "script_folder": {"source": huge},
        "raw": huge.encode(),
    }

    projected = project_auto_generation_result(source)

    assert projected == {
        "status": "staging",
        "apex_domain_id": 5,
        "route_script_id": 0,
        "script_id": 7,
        "site_package_id": 8,
        "trial_run_id": 9,
        "signal": {
            "eligible": True,
            "reason": "generation_score_threshold",
            "trigger": "generation_score_threshold",
            "success_count": 11,
            "failure_count": 2,
            "generation_score": 112,
            "site_ai_generation_attempt_count": 1,
            "next_generation_score": 100,
            "route_script_id": 0,
        },
    }
    assert "generation-marker" not in json.dumps(projected)
    assert set(projected) <= AUTO_GENERATION_RESULT_FIELDS
    assert project_auto_generation_result(projected) == projected


def test_auto_generation_projection_requires_a_known_status() -> None:
    assert project_auto_generation_result({"status": "invented", "script_id": 7}) == {}
    assert project_auto_generation_result({"script_id": 7}) == {}


def test_worker_log_projection_has_fixed_count_fields_and_string_size() -> None:
    huge = "worker-marker-" + ("x" * 1_000_000)
    logs = [
        {
            "stage": "capture",
            "event": "worker_completed",
            "worker": "process_pool",
            "ok": True,
            "timeout_seconds": 30.5,
            "reason": huge,
            "html": huge,
            "nested": {"raw": huge},
        }
        for _ in range(MAX_WORKER_LOG_ITEMS + 50)
    ]

    projected = project_worker_logs(logs)

    assert len(projected) == MAX_WORKER_LOG_ITEMS
    assert projected[0] == {
        "stage": "capture",
        "event": "worker_completed",
        "worker": "process_pool",
        "ok": True,
        "timeout_seconds": 30.5,
    }
    assert "worker-marker" not in json.dumps(projected)
    assert project_worker_logs(projected) == projected
    assert project_worker_logs(tuple(projected)) == []
