import hashlib
from datetime import UTC, datetime

from webarchiver.replay.readiness_profiles import replay_readiness_profile


def test_replay_readiness_profile_summarizes_without_payload_or_artifact_paths() -> None:
    package = {
        "manifest": {
            "capture": {
                "original_url": "https://example.com/private/page",
                "final_url": "https://example.com/private/page",
            }
        },
        "replay_ready": False,
        "replay_qa": {
            "qa_version": "2026-05-16.1",
            "status": "failed",
            "failures": ["missing_response_artifact"],
        },
        "replay_interpretation": {
            "dependency_indexes": [
                {"index": {"rewrite_decision": {"mode": "html", "should_rewrite": True}}},
                {"index": {"rewrite_decision": {"mode": "css", "should_rewrite": False}}},
            ],
            "dependency_index_failures": ["artifact 9 could not be read"],
            "dependency_qa": {
                "checked_dependency_count": 2,
                "archived_dependency_count": 1,
                "missing_dependency_count": 1,
                "missing_by_source": [{"source": "html_attr:src", "count": 1}],
            },
        },
    }
    capture = type(
        "Capture",
        (),
        {
            "url_id": 3,
            "final_url_override": None,
            "started_at": datetime(2026, 5, 11, 9, 0, tzinfo=UTC),
            "finished_at": datetime(2026, 5, 11, 9, 30, tzinfo=UTC),
        },
    )()

    profile = replay_readiness_profile(package, capture, capture_kind="get", capture_id=7)

    assert profile["capture"] == {"kind": "get", "id": 7}
    assert profile["original_url_hash_prefix"] == hashlib.sha256(b"https://example.com/private/page").hexdigest()[:16]
    assert profile["memento"]["status"] == "uri_m_headers_ready"
    assert profile["memento"]["timemap_relation_count"] == 4
    assert profile["replay_qa"] == {
        "status": "failed",
        "failure_count": 1,
        "qa_version": "2026-05-16.1",
    }
    assert profile["rewrite_profile"] == {
        "mode_counts": {"css": 1, "html": 1},
        "rewritable_artifact_count": 1,
        "pass_through_artifact_count": 1,
    }
    assert profile["dependency_profile"] == {
        "dependency_index_count": 2,
        "dependency_index_failure_count": 1,
        "checked_dependency_count": 2,
        "archived_dependency_count": 1,
        "missing_dependency_count": 1,
        "missing_by_source": [{"source": "html_attr:src", "count": 1}],
    }
    assert "https://example.com/private/page" not in str(profile)
    assert "artifact_paths_not_returned" in profile["limitations"]
