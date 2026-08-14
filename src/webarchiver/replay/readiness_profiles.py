from __future__ import annotations

import hashlib

from webarchiver.replay.memento import memento_headers_for_capture


def replay_readiness_profile(
    package: dict[str, object],
    capture: object,
    *,
    capture_kind: str,
    capture_id: int,
) -> dict[str, object]:
    replay_qa = package.get("replay_qa") if isinstance(package.get("replay_qa"), dict) else {}
    replay_interpretation = (
        package.get("replay_interpretation") if isinstance(package.get("replay_interpretation"), dict) else {}
    )
    manifest = package.get("manifest") if isinstance(package.get("manifest"), dict) else {}
    manifest_capture = manifest.get("capture") if isinstance(manifest.get("capture"), dict) else {}
    resolved_url = optional_str_value(manifest_capture.get("final_url"))
    original_url = optional_str_value(manifest_capture.get("original_url"))
    return {
        "profile": "replayweb-pywb-inspired-uri-m-replay-readiness-profile-v1",
        "source": "capture_debug_package_and_memento_headers",
        "capture": {"kind": capture_kind, "id": capture_id},
        "original_url_hash_prefix": optional_url_hash_prefix(resolved_url),
        "memento": memento_readiness_summary(
            capture,
            original_url=original_url or resolved_url,
        ),
        "replay_ready": bool(package.get("replay_ready")),
        "replay_qa": {
            "status": optional_str_value(replay_qa.get("status")),
            "failure_count": list_count(replay_qa.get("failures")),
            "qa_version": optional_str_value(replay_qa.get("qa_version")),
        },
        "rewrite_profile": rewrite_readiness_summary(replay_interpretation),
        "dependency_profile": dependency_readiness_summary(replay_interpretation),
        "limitations": [
            "compact_profile_only",
            "single_capture_only",
            "not_full_browser_replay",
            "not_access_control_decision",
            "raw_url_not_returned",
            "artifact_paths_not_returned",
            "payload_bytes_not_returned",
        ],
    }


def memento_readiness_summary(capture: object, *, original_url: str | None = None) -> dict[str, object]:
    headers = memento_headers_for_capture(capture, original_url=original_url)
    link_header = headers.get("Link", "")
    return {
        "status": "uri_m_headers_ready" if headers else "uri_m_headers_not_available",
        "memento_datetime_present": "Memento-Datetime" in headers,
        "link_relation_count": link_relation_count(link_header),
        "timegate_relation_present": 'rel="timegate"' in link_header,
        "timemap_relation_count": link_header.count('rel="timemap"'),
    }


def rewrite_readiness_summary(replay_interpretation: dict[str, object]) -> dict[str, object]:
    mode_counts: dict[str, int] = {}
    rewritable_artifact_count = 0
    pass_through_artifact_count = 0
    for entry in replay_interpretation.get("dependency_indexes", []):
        if not isinstance(entry, dict):
            continue
        index = entry.get("index")
        if not isinstance(index, dict):
            continue
        decision = index.get("rewrite_decision")
        if not isinstance(decision, dict):
            continue
        mode = optional_str_value(decision.get("mode")) or "unknown"
        mode_counts[mode] = mode_counts.get(mode, 0) + 1
        if decision.get("should_rewrite") is True:
            rewritable_artifact_count += 1
        else:
            pass_through_artifact_count += 1
    return {
        "mode_counts": dict(sorted(mode_counts.items())),
        "rewritable_artifact_count": rewritable_artifact_count,
        "pass_through_artifact_count": pass_through_artifact_count,
    }


def dependency_readiness_summary(replay_interpretation: dict[str, object]) -> dict[str, object]:
    dependency_qa = replay_interpretation.get("dependency_qa")
    qa = dependency_qa if isinstance(dependency_qa, dict) else {}
    missing_by_source = qa.get("missing_by_source")
    return {
        "dependency_index_count": list_count(replay_interpretation.get("dependency_indexes")),
        "dependency_index_failure_count": list_count(replay_interpretation.get("dependency_index_failures")),
        "checked_dependency_count": int_value(qa.get("checked_dependency_count")),
        "archived_dependency_count": int_value(qa.get("archived_dependency_count")),
        "missing_dependency_count": int_value(qa.get("missing_dependency_count")),
        "missing_by_source": missing_by_source if isinstance(missing_by_source, list) else [],
    }


def optional_url_hash_prefix(value: object) -> str | None:
    text = optional_str_value(value)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] if text is not None else None


def optional_str_value(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def list_count(value: object) -> int:
    return len(value) if isinstance(value, list) else 0


def int_value(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def link_relation_count(link_header: str) -> int:
    return link_header.count("rel=") if link_header else 0


__all__ = [
    "dependency_readiness_summary",
    "int_value",
    "link_relation_count",
    "list_count",
    "memento_readiness_summary",
    "optional_str_value",
    "optional_url_hash_prefix",
    "replay_readiness_profile",
    "rewrite_readiness_summary",
]
