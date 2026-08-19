from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from aichiver.site_ai.authoring.review.paths import (
    candidate_scope_root,
    is_valid_physical_candidate_topic,
    knowledge_path,
)


CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES = 8 * 1024
CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX = 8
CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX = 32 * 1024
APPROVED_KNOWLEDGE_MAX_TOPIC_BYTES = 64 * 1024
APPROVED_KNOWLEDGE_MAX_TOPICS = 512
APPROVED_KNOWLEDGE_MAX_TOTAL_BYTES = 8 * 1024 * 1024
APPROVED_KNOWLEDGE_MAX_TREE_ENTRIES = 4096

_CANDIDATE_NOISE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "literal_url",
        re.compile(
            r"(?ix)(?:"
            r"\b(?:https?|wss?)://|(?:^|[\s<(])www\."
            r"|(?<!\w)/(?:[\w.-]+/)+[\w{}*?=&.%:+~-]+"
            r")"
        ),
    ),
    (
        "run_specific_identifier",
        re.compile(
            r"(?ix)(?:"
            r"\b(?:capture|artifact|apex|package|job|script|run|post|thread|user|work|item|entity)"
            r"[\s_-]*(?:id\s*)?(?:[:=#]\s*)?-?[0-9][a-z0-9_-]*\b"
            r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b"
            r")"
        ),
    ),
    (
        "literal_selector",
        re.compile(
            r"(?ix)(?:"
            r"\b(?:css[\s_-]*|xpath[\s_-]*)?selector\s*[:=]\s*\S+"
            r"|`(?:[#.][a-z_][\w-]*(?:[ >+~:\[].*)?|//[a-z*][^`]*)`"
            r")"
        ),
    ),
    (
        "run_specific_timestamp",
        re.compile(
            r"\b20\d{2}-[01]\d-[0-3]\d(?:[T ][0-2]\d:[0-5]\d"
            r"(?::[0-6]\d(?:\.\d+)?)?Z?)?\b"
        ),
    ),
    (
        "transient_run_log",
        re.compile(
            r"(?i)\b(?:this|current|previous)\s+(?:run|session|attempt)\b|"
            r"\b(?:one[ -]off|transient)\s+(?:error|failure|fault)\b"
        ),
    ),
)


class CandidateKnowledgeNoiseError(ValueError):
    """A candidate contains current-site or current-run details."""

    def __init__(self, issues: Iterable[str]) -> None:
        self.issues = tuple(dict.fromkeys(str(issue) for issue in issues if str(issue)))
        super().__init__(
            "candidate knowledge must contain reusable cross-site or site-type principles; "
            f"remove these noise classes: {', '.join(self.issues)}"
        )


class CandidateKnowledgeBudgetError(ValueError):
    """One candidate library exceeded a bounded storage budget."""


def candidate_knowledge_noise_issues(
    content: str,
    *,
    forbidden_terms: Iterable[str] = (),
) -> list[str]:
    """Return bounded reason codes for non-reusable candidate details."""

    text = str(content or "")
    issues = [
        name for name, pattern in _CANDIDATE_NOISE_PATTERNS if pattern.search(text)
    ]
    folded = text.casefold()
    for term in forbidden_terms:
        normalized = str(term or "").strip().casefold()
        if normalized and normalized in folded:
            issues.append("current_site_term")
            break
    return list(dict.fromkeys(issues))


def enforce_candidate_knowledge_budget(
    scoped_relative: Path,
    content: str,
    *,
    apex_domain_id: int,
    candidate_scope_id: str,
) -> None:
    payload = str(content).encode("utf-8")
    if len(payload) > CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES:
        raise CandidateKnowledgeBudgetError(
            "candidate topic exceeds the per-topic byte budget"
        )

    scope_root = candidate_scope_root(
        apex_domain_id,
        candidate_scope_id=candidate_scope_id,
    )
    target = knowledge_path(scoped_relative.as_posix())
    files = (
        [
            path
            for path in scope_root.rglob("*.md")
            if path.is_file()
            and not path.is_symlink()
            and is_valid_physical_candidate_topic(path, scope_root=scope_root)
        ]
        if scope_root.is_dir() and not scope_root.is_symlink()
        else []
    )
    existing = target if target in files else None
    resulting_count = len(files) + (0 if existing is not None else 1)
    if resulting_count > CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX:
        raise CandidateKnowledgeBudgetError(
            "candidate knowledge exceeds the per-apex topic-count budget"
        )
    current_total = sum(path.stat().st_size for path in files)
    old_size = existing.stat().st_size if existing is not None else 0
    if (
        current_total - old_size + len(payload)
        > CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX
    ):
        raise CandidateKnowledgeBudgetError(
            "candidate knowledge exceeds the per-apex total byte budget"
        )


__all__ = [
    "APPROVED_KNOWLEDGE_MAX_TOPICS",
    "APPROVED_KNOWLEDGE_MAX_TOPIC_BYTES",
    "APPROVED_KNOWLEDGE_MAX_TOTAL_BYTES",
    "APPROVED_KNOWLEDGE_MAX_TREE_ENTRIES",
    "CANDIDATE_KNOWLEDGE_MAX_TOPICS_PER_APEX",
    "CANDIDATE_KNOWLEDGE_MAX_TOPIC_BYTES",
    "CANDIDATE_KNOWLEDGE_MAX_TOTAL_BYTES_PER_APEX",
    "CandidateKnowledgeBudgetError",
    "CandidateKnowledgeNoiseError",
    "candidate_knowledge_noise_issues",
]
