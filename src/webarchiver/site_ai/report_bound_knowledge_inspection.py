"""Inspect candidate knowledge only through its finalized run report.

This host-only boundary accepts one report identity, derives the one fixed
snapshot location, and validates the report summary against a detached copy of
the immutable snapshot.  It deliberately exposes no arbitrary manifest,
digest, path-selection, promotion, command, or network capability.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import tempfile
from typing import Mapping

from webarchiver.site_ai.knowledge_review import (
    CANDIDATE_REVIEW_SNAPSHOT_PROFILE,
    inspect_candidate_review_snapshot,
)
from webarchiver.site_ai.package_tree import (
    PackageTree,
    PackageTreeCaptureLimits,
    REGULAR_FILE_MODE,
)
from webarchiver.site_ai.review_assets import (
    CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX,
    CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX,
)
from webarchiver.site_ai.safe_report_projection import (
    _LoadedRealGenerationReport,
    _load_real_generation_report,
    _require_loaded_report_unchanged,
    project_real_generation_report,
)

REPORT_BOUND_KNOWLEDGE_INSPECTION_ERROR = (
    "report-bound candidate knowledge inspection unavailable"
)

_SNAPSHOT_DIRECTORY = "candidate-knowledge-review"
_MANIFEST_RELATIVE = f"{_SNAPSHOT_DIRECTORY}/manifest.json"
_REVIEW_CLI = "scripts/review_site_ai_candidate_knowledge.py"
_BASELINE_PROFILE = "webarchiver-site-ai-candidate-knowledge-baseline-summary-v1"
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_REVIEW_SECTION_KEYS = frozenset(
    {
        "status",
        "profile",
        "manifest",
        "snapshot_sha256",
        "candidate_baseline",
        "topic_count",
        "bytes",
        "candidate_topics",
        "requires_explicit_review",
        "automatic_promotion",
        "review_cli",
    }
)
_BASELINE_KEYS = frozenset({"profile", "topic_count", "sha256"})
_CANDIDATE_TOPIC_KEYS = frozenset({"path", "sha256"})
_INSPECTION_KEYS = frozenset(
    {
        "status",
        "profile",
        "snapshot_sha256",
        "captured_at",
        "candidate_baseline",
        "topics",
        "review_required",
    }
)
_INSPECTION_TOPIC_KEYS = frozenset(
    {
        "candidate_path",
        "candidate_sha256",
        "suggested_approved_path",
        "expected_approved_sha256",
        "content",
    }
)
_SNAPSHOT_LIMITS = PackageTreeCaptureLimits(
    max_files=CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX + 1,
    max_entries=64,
    max_file_bytes=128 * 1024,
    max_total_bytes=128 * 1024 + CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX,
    max_depth=8,
    max_total_path_bytes=16 * 1024,
)


class ReportBoundKnowledgeInspectionError(RuntimeError):
    """The report-bound candidate knowledge snapshot is unavailable."""


def inspect_report_candidate_knowledge(
    report_path: str | Path,
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> dict[str, object]:
    """Return review content bound to one exact finalized run report."""

    loaded: _LoadedRealGenerationReport | None = None
    result: dict[str, object] | None = None
    failed = False
    try:
        loaded = _load_real_generation_report(report_path)
        result = _inspect_loaded_report(
            loaded,
            expected_round=expected_round,
            expected_model=expected_model,
            expected_effort=expected_effort,
            expected_timeout_seconds=expected_timeout_seconds,
        )
    except Exception:
        failed = True
    if loaded is not None:
        try:
            _require_loaded_report_unchanged(loaded)
        except Exception:
            failed = True
    if failed or result is None:
        raise ReportBoundKnowledgeInspectionError(
            REPORT_BOUND_KNOWLEDGE_INSPECTION_ERROR
        ) from None
    return result


def _inspect_loaded_report(
    loaded: _LoadedRealGenerationReport,
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> dict[str, object]:
    # The public projection performs the canonical core/report identity checks.
    project_real_generation_report(
        loaded.document,
        expected_round=expected_round,
        expected_model=expected_model,
        expected_effort=expected_effort,
        expected_timeout_seconds=expected_timeout_seconds,
    )
    review, cleanup = _review_sections(loaded.document)
    snapshot_sha256 = str(review["snapshot_sha256"])

    snapshot_root = loaded.path.parent / _SNAPSHOT_DIRECTORY
    source_tree = PackageTree.capture(snapshot_root, limits=_SNAPSHOT_LIMITS)
    with tempfile.TemporaryDirectory(
        prefix="webarchiver-report-knowledge-review-"
    ) as temporary:
        detached_root = Path(temporary) / _SNAPSHOT_DIRECTORY
        _materialize_read_only(source_tree, detached_root)
        inspected = inspect_candidate_review_snapshot(
            detached_root / "manifest.json",
            expected_snapshot_sha256=snapshot_sha256,
        )
        if PackageTree.capture(detached_root, limits=_SNAPSHOT_LIMITS) != source_tree:
            raise ValueError("detached candidate knowledge snapshot changed")

    if PackageTree.capture(snapshot_root, limits=_SNAPSHOT_LIMITS) != source_tree:
        raise ValueError("candidate knowledge snapshot changed during inspection")
    _require_inspection_binding(inspected, review=review, cleanup=cleanup)
    return inspected


def _review_sections(
    document: Mapping[str, object],
) -> tuple[dict[str, object], dict[str, object]]:
    sections = document.get("sections")
    if type(sections) is not dict:
        raise ValueError("candidate knowledge report sections are unavailable")
    review = sections.get("candidate_knowledge_review")
    cleanup = sections.get("candidate_knowledge_cleanup")
    if type(review) is not dict or set(review) != _REVIEW_SECTION_KEYS:
        raise ValueError("candidate knowledge review section is invalid")
    if cleanup != {"status": "ready", "removed": True}:
        raise ValueError("candidate knowledge cleanup section is invalid")

    baseline = review.get("candidate_baseline")
    topics = review.get("candidate_topics")
    topic_count = review.get("topic_count")
    byte_count = review.get("bytes")
    if (
        review.get("status") != "ready"
        or review.get("profile") != CANDIDATE_REVIEW_SNAPSHOT_PROFILE
        or review.get("manifest") != _MANIFEST_RELATIVE
        or review.get("review_cli") != _REVIEW_CLI
        or review.get("requires_explicit_review") is not True
        or review.get("automatic_promotion") is not False
        or not _sha256(review.get("snapshot_sha256"))
        or type(topic_count) is not int
        or not 0 <= topic_count <= CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX
        or type(byte_count) is not int
        or not 0 <= byte_count <= CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX
        or type(baseline) is not dict
        or set(baseline) != _BASELINE_KEYS
        or baseline.get("profile") != _BASELINE_PROFILE
        or type(baseline.get("topic_count")) is not int
        or not 0
        <= baseline.get("topic_count")
        <= CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX
        or not _sha256(baseline.get("sha256"))
        or type(topics) is not list
        or len(topics) != topic_count
    ):
        raise ValueError("candidate knowledge review section is invalid")

    normalized_topics: list[dict[str, object]] = []
    for topic in topics:
        if (
            type(topic) is not dict
            or set(topic) != _CANDIDATE_TOPIC_KEYS
            or type(topic.get("path")) is not str
            or not topic.get("path")
            or not _sha256(topic.get("sha256"))
        ):
            raise ValueError("candidate knowledge review topic is invalid")
        normalized_topics.append({"path": topic["path"], "sha256": topic["sha256"]})
    if len({str(topic["path"]) for topic in normalized_topics}) != len(
        normalized_topics
    ):
        raise ValueError("candidate knowledge review topics are not unique")
    return review, cleanup


def _require_inspection_binding(
    inspected: object,
    *,
    review: Mapping[str, object],
    cleanup: Mapping[str, object],
) -> None:
    if (
        type(inspected) is not dict
        or set(inspected) != _INSPECTION_KEYS
        or inspected.get("status") != "ready"
        or inspected.get("profile") != review.get("profile")
        or inspected.get("snapshot_sha256") != review.get("snapshot_sha256")
        or inspected.get("candidate_baseline") != review.get("candidate_baseline")
        or cleanup != {"status": "ready", "removed": True}
    ):
        raise ValueError("candidate knowledge inspection is not report-bound")
    topics = inspected.get("topics")
    if type(topics) is not list:
        raise ValueError("candidate knowledge inspection topics are invalid")
    projected: list[dict[str, object]] = []
    total_bytes = 0
    for topic in topics:
        if type(topic) is not dict or set(topic) != _INSPECTION_TOPIC_KEYS:
            raise ValueError("candidate knowledge inspection topic is invalid")
        path = topic.get("candidate_path")
        digest = topic.get("candidate_sha256")
        content = topic.get("content")
        if type(path) is not str or not _sha256(digest) or type(content) is not str:
            raise ValueError("candidate knowledge inspection topic is invalid")
        payload = content.encode("utf-8")
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("candidate knowledge inspection content is unbound")
        total_bytes += len(payload)
        projected.append({"path": path, "sha256": digest})
    if (
        projected != review.get("candidate_topics")
        or len(projected) != review.get("topic_count")
        or total_bytes != review.get("bytes")
    ):
        raise ValueError("candidate knowledge inspection summary is unbound")


def _materialize_read_only(tree: PackageTree, destination: Path) -> None:
    destination.mkdir(mode=0o700)
    for entry in tree.entries:
        if entry.mode != REGULAR_FILE_MODE:
            raise ValueError("candidate knowledge snapshot contains executable content")
        target = destination.joinpath(*entry.path.split("/"))
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_CLOEXEC", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(target, flags, 0o400)
        try:
            view = memoryview(entry.data)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:
                    raise OSError("candidate knowledge snapshot copy failed")
                view = view[written:]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _sha256(value: object) -> bool:
    return type(value) is str and _SHA256_RE.fullmatch(value) is not None


__all__ = [
    "REPORT_BOUND_KNOWLEDGE_INSPECTION_ERROR",
    "ReportBoundKnowledgeInspectionError",
    "inspect_report_candidate_knowledge",
]
