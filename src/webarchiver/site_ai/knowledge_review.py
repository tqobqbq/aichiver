from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterable, Mapping

from webarchiver.site_ai.review_assets import (
    CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX,
    CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES,
    CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX,
    CandidateKnowledgeBaseline,
    CandidateKnowledgeBudgetError,
    CandidateKnowledgeNoiseError,
    approved_knowledge_sha256,
    candidate_knowledge_snapshot,
    read_global_knowledge,
    require_candidate_knowledge_baseline,
    write_reviewed_global_knowledge,
)


CANDIDATE_REVIEW_SNAPSHOT_PROFILE = (
    "webarchiver-site-ai-candidate-knowledge-review-v3"
)
_LEGACY_CANDIDATE_REVIEW_SNAPSHOT_PROFILE = (
    "webarchiver-site-ai-candidate-knowledge-review-v2"
)
_CANDIDATE_BASELINE_SUMMARY_PROFILE = (
    "webarchiver-site-ai-candidate-knowledge-baseline-summary-v1"
)
_FORBIDDEN_LITERAL_DIGEST_PROFILE = (
    "webarchiver-site-ai-forbidden-literal-digests-v1"
)
_FORBIDDEN_LITERAL_HASH_CONTEXT = (
    b"webarchiver-site-ai-forbidden-literal-digest-v1\0"
)
_FORBIDDEN_LITERAL_SALT_BYTES = 32
_MANIFEST_NAME = "manifest.json"
_TOPICS_DIR = "topics"
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_MAX_MANIFEST_BYTES = 128 * 1024
_MAX_FORBIDDEN_TERMS = 64
_MAX_FORBIDDEN_TERM_BYTES = 4 * 1024
_MAX_FORBIDDEN_LITERAL_HASH_CHARACTERS = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class CandidateReviewTopic:
    candidate_path: str
    storage_path: str
    payload: bytes
    sha256: str


@dataclass(frozen=True, slots=True)
class CandidateForbiddenLiteralDigest:
    casefold_characters: int
    sha256: str


@dataclass(frozen=True, slots=True)
class CandidateReviewSnapshot:
    manifest_path: Path
    profile: str
    snapshot_sha256: str
    captured_at: str
    apex_domain_id: int
    candidate_baseline_sha256: str | None
    candidate_baseline_topic_count: int | None
    forbidden_literal_salt: bytes
    forbidden_literal_digests: tuple[CandidateForbiddenLiteralDigest, ...]
    topics: tuple[CandidateReviewTopic, ...]


def capture_candidate_review_snapshot(
    destination: Path,
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
    candidate_baseline: CandidateKnowledgeBaseline,
    forbidden_terms: Iterable[str] = (),
    captured_at: str | None = None,
) -> dict[str, object]:
    """Publish the current invocation's durable host-only note proposals.

    Candidate files remain unapproved data.  The returned digest covers the
    manifest, which binds both the sealed pre-invocation baseline summary and
    every new or changed topic byte-for-byte. A later fresh-round reset may
    remove the live candidate namespace without making this snapshot unusable.
    """

    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ValueError("candidate review snapshot destination already exists")
    _positive_apex_id(apex_domain_id)
    baseline = require_candidate_knowledge_baseline(
        candidate_baseline,
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    baseline_topics = baseline.as_dict()
    normalized_forbidden = _normalize_forbidden_literals(forbidden_terms)
    forbidden_literal_salt = secrets.token_bytes(_FORBIDDEN_LITERAL_SALT_BYTES)
    forbidden_literal_digests = _forbidden_literal_digests(
        normalized_forbidden,
        salt=forbidden_literal_salt,
    )
    current_before = candidate_knowledge_snapshot(
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    if len(current_before) > CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX:
        raise ValueError("candidate review snapshot exceeds its topic-count budget")
    delta_before = {
        path: digest
        for path, digest in current_before.items()
        if baseline_topics.get(path) != digest
    }
    if len(delta_before) > CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX:
        raise ValueError("candidate review snapshot exceeds its topic-count budget")
    topics: list[CandidateReviewTopic] = []
    total_bytes = 0
    for candidate_path, expected_sha256 in sorted(delta_before.items()):
        storage_path = _topic_storage_path(candidate_path)
        result = read_global_knowledge(
            candidate_path,
            max_chars=CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES + 1,
            candidate_apex_domain_id=apex_domain_id,
            candidate_scope_id=candidate_scope_id,
        )
        if result.get("has_more") is not False:
            raise RuntimeError("candidate review topic exceeds its bounded snapshot read")
        payload = str(result.get("content", "")).encode("utf-8")
        if len(payload) > CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES:
            raise ValueError("candidate review topic exceeds its byte budget")
        total_bytes += len(payload)
        if total_bytes > CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX:
            raise ValueError("candidate review snapshot exceeds its total byte budget")
        observed = hashlib.sha256(payload).hexdigest()
        if observed != expected_sha256:
            raise RuntimeError("candidate knowledge changed while snapshotting")
        topics.append(
            CandidateReviewTopic(
                candidate_path=candidate_path,
                storage_path=storage_path,
                payload=payload,
                sha256=observed,
            )
        )
    if candidate_knowledge_snapshot(
        apex_domain_id=apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    ) != current_before:
        raise RuntimeError("candidate knowledge changed while snapshotting")

    timestamp = str(captured_at or datetime.now(UTC).isoformat())
    manifest = {
        "profile": CANDIDATE_REVIEW_SNAPSHOT_PROFILE,
        "captured_at": timestamp,
        "apex_domain_id": int(apex_domain_id),
        "candidate_baseline": {
            "profile": _CANDIDATE_BASELINE_SUMMARY_PROFILE,
            "topic_count": baseline.topic_count,
            "sha256": baseline.sha256,
        },
        "review_forbidden_literal_digests": {
            "profile": _FORBIDDEN_LITERAL_DIGEST_PROFILE,
            "salt": forbidden_literal_salt.hex(),
            "checks": [
                {
                    "casefold_characters": check.casefold_characters,
                    "sha256": check.sha256,
                }
                for check in forbidden_literal_digests
            ],
        },
        "topics": [
            {
                "candidate_path": topic.candidate_path,
                "storage_path": topic.storage_path,
                "bytes": len(topic.payload),
                "sha256": topic.sha256,
            }
            for topic in topics
        ],
    }
    manifest_payload = _json_bytes(manifest)
    snapshot_sha256 = hashlib.sha256(manifest_payload).hexdigest()
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(
        tempfile.mkdtemp(prefix=f".{destination.name}.", dir=destination.parent)
    )
    try:
        os.chmod(temporary, 0o700)
        for topic in topics:
            path = temporary / topic.storage_path
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_new_file(path, topic.payload)
        _write_new_file(temporary / _MANIFEST_NAME, manifest_payload)
        load_candidate_review_snapshot(
            temporary / _MANIFEST_NAME,
            expected_snapshot_sha256=snapshot_sha256,
        )
        os.replace(temporary, destination)
        _sync_directory(destination.parent)
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return {
        "status": "ready",
        "profile": CANDIDATE_REVIEW_SNAPSHOT_PROFILE,
        "manifest": _MANIFEST_NAME,
        "snapshot_sha256": snapshot_sha256,
        "candidate_baseline": {
            "profile": _CANDIDATE_BASELINE_SUMMARY_PROFILE,
            "topic_count": baseline.topic_count,
            "sha256": baseline.sha256,
        },
        "topic_count": len(topics),
        "bytes": total_bytes,
        "candidate_topics": [
            {"path": topic.candidate_path, "sha256": topic.sha256}
            for topic in topics
        ],
        "requires_explicit_review": True,
        "automatic_promotion": False,
    }


def load_candidate_review_snapshot(
    manifest_path: Path,
    *,
    expected_snapshot_sha256: str,
) -> CandidateReviewSnapshot:
    manifest_path = Path(manifest_path)
    expected = _require_sha256(
        expected_snapshot_sha256,
        label="expected candidate review snapshot",
    )
    payload = _read_plain_bounded_file(manifest_path, max_bytes=_MAX_MANIFEST_BYTES)
    observed = hashlib.sha256(payload).hexdigest()
    if observed != expected:
        raise ValueError("candidate review snapshot changed during review")
    try:
        manifest = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("candidate review snapshot manifest is malformed") from exc
    if not isinstance(manifest, dict):
        raise ValueError("candidate review snapshot manifest is malformed")
    profile = manifest.get("profile")
    if profile == CANDIDATE_REVIEW_SNAPSHOT_PROFILE:
        if set(manifest) != {
            "profile",
            "captured_at",
            "apex_domain_id",
            "candidate_baseline",
            "review_forbidden_literal_digests",
            "topics",
        }:
            raise ValueError("candidate review snapshot manifest is malformed")
        baseline_sha256, baseline_topic_count = _load_candidate_baseline_summary(
            manifest.get("candidate_baseline")
        )
    elif profile == _LEGACY_CANDIDATE_REVIEW_SNAPSHOT_PROFILE:
        if set(manifest) != {
            "profile",
            "captured_at",
            "apex_domain_id",
            "review_forbidden_literal_digests",
            "topics",
        }:
            raise ValueError("candidate review snapshot manifest is malformed")
        baseline_sha256 = None
        baseline_topic_count = None
    else:
        raise ValueError("candidate review snapshot profile is unsupported")
    captured_at = manifest.get("captured_at")
    if not isinstance(captured_at, str) or not captured_at.strip():
        raise ValueError("candidate review snapshot manifest is malformed")
    apex_domain_id = _positive_apex_id(manifest.get("apex_domain_id"))
    forbidden_literal_salt, forbidden_literal_digests = (
        _load_forbidden_literal_digests(
            manifest.get("review_forbidden_literal_digests")
        )
    )

    raw_topics = manifest.get("topics")
    if (
        not isinstance(raw_topics, list)
        or len(raw_topics) > CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX
    ):
        raise ValueError("candidate review snapshot manifest is malformed")
    topics: list[CandidateReviewTopic] = []
    seen: set[str] = set()
    for item in raw_topics:
        if not isinstance(item, dict) or set(item) != {
            "candidate_path",
            "storage_path",
            "bytes",
            "sha256",
        }:
            raise ValueError("candidate review snapshot manifest is malformed")
        candidate_path = item.get("candidate_path")
        storage_path = item.get("storage_path")
        size = item.get("bytes")
        sha256 = item.get("sha256")
        if (
            not isinstance(candidate_path, str)
            or candidate_path in seen
            or not isinstance(storage_path, str)
            or storage_path != _topic_storage_path(candidate_path)
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size < 0
            or size > CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES
            or not isinstance(sha256, str)
        ):
            raise ValueError("candidate review snapshot manifest is malformed")
        digest = _require_sha256(sha256, label="candidate review topic")
        topic_path = manifest_path.parent / storage_path
        topic_payload = _read_plain_bounded_file(
            topic_path,
            max_bytes=CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES,
        )
        if (
            len(topic_payload) != size
            or hashlib.sha256(topic_payload).hexdigest() != digest
        ):
            raise ValueError("candidate review topic changed during review")
        try:
            topic_payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("candidate review topic is not UTF-8") from exc
        topics.append(
            CandidateReviewTopic(
                candidate_path=candidate_path,
                storage_path=storage_path,
                payload=topic_payload,
                sha256=digest,
            )
        )
        seen.add(candidate_path)
    if (
        [topic.candidate_path for topic in topics] != sorted(seen)
        or sum(len(topic.payload) for topic in topics)
        > CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX
    ):
        raise ValueError("candidate review snapshot manifest is not canonical")
    expected_topic_files = {
        (manifest_path.parent / topic.storage_path).absolute() for topic in topics
    }
    topics_root = manifest_path.parent / _TOPICS_DIR
    observed_topic_files = (
        {
            path.absolute()
            for path in topics_root.rglob("*")
            if path.is_file() and not path.is_symlink()
        }
        if topics_root.is_dir() and not topics_root.is_symlink()
        else set()
    )
    if observed_topic_files != expected_topic_files:
        raise ValueError("candidate review snapshot contains unmanifested topic files")
    return CandidateReviewSnapshot(
        manifest_path=manifest_path,
        profile=str(profile),
        snapshot_sha256=observed,
        captured_at=captured_at,
        apex_domain_id=apex_domain_id,
        candidate_baseline_sha256=baseline_sha256,
        candidate_baseline_topic_count=baseline_topic_count,
        forbidden_literal_salt=forbidden_literal_salt,
        forbidden_literal_digests=forbidden_literal_digests,
        topics=tuple(topics),
    )


def inspect_candidate_review_snapshot(
    manifest_path: Path,
    *,
    expected_snapshot_sha256: str,
) -> dict[str, object]:
    """Return host-review content plus the current approved CAS state."""

    snapshot = load_candidate_review_snapshot(
        manifest_path,
        expected_snapshot_sha256=expected_snapshot_sha256,
    )
    return {
        "status": "ready",
        "profile": snapshot.profile,
        "snapshot_sha256": snapshot.snapshot_sha256,
        "captured_at": snapshot.captured_at,
        "candidate_baseline": (
            None
            if snapshot.candidate_baseline_sha256 is None
            else {
                "profile": _CANDIDATE_BASELINE_SUMMARY_PROFILE,
                "topic_count": snapshot.candidate_baseline_topic_count,
                "sha256": snapshot.candidate_baseline_sha256,
            }
        ),
        "topics": [
            {
                "candidate_path": topic.candidate_path,
                "candidate_sha256": topic.sha256,
                "suggested_approved_path": _suggested_approved_path(
                    topic.candidate_path
                ),
                "expected_approved_sha256": approved_knowledge_sha256(
                    _suggested_approved_path(topic.candidate_path)
                ),
                "content": topic.payload.decode("utf-8"),
            }
            for topic in snapshot.topics
        ],
        "review_required": (
            "Edit or explicitly approve generic content, then attest that it contains "
            "no current-site, subject, selector, identifier, timestamp, or transient-run detail."
        ),
    }


def promote_candidate_review_snapshot(
    manifest_path: Path,
    *,
    expected_snapshot_sha256: str,
    candidate_path: str,
    expected_candidate_sha256: str,
    approved_path: str,
    reviewed_content: str,
    expected_approved_sha256: str,
    reviewed_generic_attestation: bool,
    additional_forbidden_terms: Iterable[str] = (),
) -> dict[str, object]:
    """Explicitly promote one reviewed snapshot topic with full CAS binding."""

    if reviewed_generic_attestation is not True:
        raise ValueError("generic knowledge review attestation is required")
    snapshot = load_candidate_review_snapshot(
        manifest_path,
        expected_snapshot_sha256=expected_snapshot_sha256,
    )
    expected_candidate = _require_sha256(
        expected_candidate_sha256,
        label="expected candidate topic",
    )
    topic = next(
        (
            item
            for item in snapshot.topics
            if item.candidate_path == str(candidate_path)
        ),
        None,
    )
    if topic is None:
        raise ValueError("candidate review topic is unavailable")
    if topic.sha256 != expected_candidate:
        raise ValueError("candidate review topic changed during review")
    content = str(reviewed_content)
    content_payload = content.encode("utf-8")
    if len(content_payload) > CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES:
        raise CandidateKnowledgeBudgetError(
            "approved topic exceeds the reviewed per-topic byte budget"
        )
    if _contains_forbidden_literal(
        f"{approved_path}\n{content}",
        salt=snapshot.forbidden_literal_salt,
        checks=snapshot.forbidden_literal_digests,
    ):
        raise CandidateKnowledgeNoiseError(("current_site_term",))
    write_reviewed_global_knowledge(
        approved_path,
        content,
        expected_approved_sha256=expected_approved_sha256,
        forbidden_terms=additional_forbidden_terms,
    )
    reviewed_sha256 = hashlib.sha256(content_payload).hexdigest()
    return {
        "status": "promoted",
        "profile": "webarchiver-site-ai-knowledge-promotion-receipt-v1",
        "promoted_at": datetime.now(UTC).isoformat(),
        "snapshot_sha256": snapshot.snapshot_sha256,
        "candidate_path": topic.candidate_path,
        "candidate_sha256": topic.sha256,
        "approved_path": str(approved_path),
        "previous_approved_sha256": str(expected_approved_sha256),
        "approved_sha256": reviewed_sha256,
        "approved_bytes": len(content_payload),
        "reviewed_generic_attestation": True,
    }


def _normalize_forbidden_literals(values: Iterable[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    seen: set[str] = set()
    for value in values:
        item = str(value or "").strip()
        if not item:
            continue
        if len(item.encode("utf-8")) > _MAX_FORBIDDEN_TERM_BYTES:
            raise ValueError("candidate review forbidden term is too large")
        item = item.casefold()
        if len(item.encode("utf-8")) > _MAX_FORBIDDEN_TERM_BYTES:
            raise ValueError("candidate review forbidden term is too large")
        if item in seen:
            continue
        normalized.append(item)
        seen.add(item)
    if len(normalized) > _MAX_FORBIDDEN_TERMS:
        raise ValueError("candidate review has too many forbidden terms")
    return tuple(normalized)


def _forbidden_literal_sha256(*, salt: bytes, literal: str) -> str:
    digest = hashlib.sha256()
    digest.update(_FORBIDDEN_LITERAL_HASH_CONTEXT)
    digest.update(salt)
    digest.update(literal.encode("utf-8"))
    return digest.hexdigest()


def _forbidden_literal_digests(
    literals: Iterable[str],
    *,
    salt: bytes,
) -> tuple[CandidateForbiddenLiteralDigest, ...]:
    checks = [
        CandidateForbiddenLiteralDigest(
            casefold_characters=len(literal),
            sha256=_forbidden_literal_sha256(salt=salt, literal=literal),
        )
        for literal in literals
    ]
    return tuple(
        sorted(checks, key=lambda check: (check.casefold_characters, check.sha256))
    )


def _load_candidate_baseline_summary(value: object) -> tuple[str, int]:
    if not isinstance(value, dict) or set(value) != {
        "profile",
        "topic_count",
        "sha256",
    }:
        raise ValueError("candidate review snapshot manifest is malformed")
    if value.get("profile") != _CANDIDATE_BASELINE_SUMMARY_PROFILE:
        raise ValueError("candidate review baseline profile is unsupported")
    topic_count = value.get("topic_count")
    sha256 = value.get("sha256")
    if (
        isinstance(topic_count, bool)
        or not isinstance(topic_count, int)
        or topic_count < 0
        or topic_count > CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX
    ):
        raise ValueError("candidate review snapshot manifest is malformed")
    return _require_sha256(sha256, label="candidate review baseline"), topic_count


def _load_forbidden_literal_digests(
    value: object,
) -> tuple[bytes, tuple[CandidateForbiddenLiteralDigest, ...]]:
    if not isinstance(value, dict) or set(value) != {"profile", "salt", "checks"}:
        raise ValueError("candidate review snapshot manifest is malformed")
    if value.get("profile") != _FORBIDDEN_LITERAL_DIGEST_PROFILE:
        raise ValueError("candidate review forbidden literal profile is unsupported")
    raw_salt = value.get("salt")
    if not isinstance(raw_salt, str) or _SHA256_RE.fullmatch(raw_salt) is None:
        raise ValueError("candidate review snapshot manifest is malformed")
    raw_checks = value.get("checks")
    if not isinstance(raw_checks, list) or len(raw_checks) > _MAX_FORBIDDEN_TERMS:
        raise ValueError("candidate review snapshot manifest is malformed")
    checks: list[CandidateForbiddenLiteralDigest] = []
    seen: set[tuple[int, str]] = set()
    for item in raw_checks:
        if not isinstance(item, dict) or set(item) != {
            "casefold_characters",
            "sha256",
        }:
            raise ValueError("candidate review snapshot manifest is malformed")
        characters = item.get("casefold_characters")
        sha256 = item.get("sha256")
        if (
            isinstance(characters, bool)
            or not isinstance(characters, int)
            or characters <= 0
            or characters > _MAX_FORBIDDEN_TERM_BYTES
            or not isinstance(sha256, str)
        ):
            raise ValueError("candidate review snapshot manifest is malformed")
        digest = _require_sha256(sha256, label="candidate review forbidden literal")
        identity = (characters, digest)
        if identity in seen:
            raise ValueError("candidate review snapshot manifest is not canonical")
        checks.append(
            CandidateForbiddenLiteralDigest(
                casefold_characters=characters,
                sha256=digest,
            )
        )
        seen.add(identity)
    canonical = sorted(
        checks,
        key=lambda check: (check.casefold_characters, check.sha256),
    )
    if checks != canonical:
        raise ValueError("candidate review snapshot manifest is not canonical")
    return bytes.fromhex(raw_salt), tuple(checks)


def _contains_forbidden_literal(
    content: str,
    *,
    salt: bytes,
    checks: Iterable[CandidateForbiddenLiteralDigest],
) -> bool:
    folded = str(content or "").casefold()
    digests_by_length: dict[int, set[str]] = {}
    for check in checks:
        digests_by_length.setdefault(check.casefold_characters, set()).add(
            check.sha256
        )
    work = sum(
        max(0, len(folded) - characters + 1) * characters
        for characters in digests_by_length
    )
    if work > _MAX_FORBIDDEN_LITERAL_HASH_CHARACTERS:
        raise ValueError("candidate review forbidden literal check exceeds its work budget")
    for characters, expected in sorted(digests_by_length.items()):
        if characters > len(folded):
            continue
        for start in range(len(folded) - characters + 1):
            observed = _forbidden_literal_sha256(
                salt=salt,
                literal=folded[start : start + characters],
            )
            if observed in expected:
                return True
    return False


def _topic_storage_path(candidate_path: str) -> str:
    raw = str(candidate_path or "")
    if raw.startswith("/") or "\\" in raw:
        raise ValueError("candidate review topic path is unsafe")
    path = Path(raw)
    if (
        path.is_absolute()
        or path.suffix.lower() != ".md"
        or any(part in {"", ".", ".."} for part in path.parts)
        or not path.parts
        or path.parts[0] != "candidate"
    ):
        raise ValueError("candidate review topic path is unsafe")
    tail = path.parts[1:]
    principles = len(tail) >= 2 and tail[0] == "principles"
    site_type = len(tail) >= 3 and tail[0] == "site-types"
    if not principles and not site_type:
        raise ValueError("candidate review topic path is uncategorized")
    return (Path(_TOPICS_DIR).joinpath(*tail)).as_posix()


def _suggested_approved_path(candidate_path: str) -> str:
    _topic_storage_path(candidate_path)
    return Path(*Path(candidate_path).parts[1:]).as_posix()


def _positive_apex_id(value: object) -> int:
    try:
        normalized = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError("candidate review snapshot requires a positive apex id") from exc
    if isinstance(value, bool) or normalized <= 0:
        raise ValueError("candidate review snapshot requires a positive apex id")
    return normalized


def _require_sha256(value: object, *, label: str) -> str:
    normalized = str(value or "")
    if _SHA256_RE.fullmatch(normalized) is None:
        raise ValueError(f"{label} SHA-256 is invalid")
    return normalized


def _json_bytes(value: Mapping[str, object]) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")


def _write_new_file(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        os.close(descriptor)


def _read_plain_bounded_file(path: Path, *, max_bytes: int) -> bytes:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise ValueError("candidate review snapshot file is unavailable") from exc
    if path.is_symlink() or not path.is_file() or metadata.st_size > max_bytes:
        raise ValueError("candidate review snapshot file is not a bounded plain file")
    payload = path.read_bytes()
    if len(payload) > max_bytes:
        raise ValueError("candidate review snapshot file is not a bounded plain file")
    return payload


def _sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
