"""Published keyword snapshots: the topic profile plus pinned and label-validated terms."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path
from threading import RLock

from aichiver.extract.primitives.lexical import normalize_text
from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.keyword_matcher import (
    KeywordMatcherSnapshot,
    MAX_MATCHER_SNAPSHOT_BYTES, MAX_MATCHER_TERM_BYTES, MAX_MATCHER_TERMS, MAX_TERM_CODEPOINTS,
)
from aichiver.learning.topic.profile import TopicProfile
from aichiver.learning.topic.term_evidence import TermCandidateEvidence
from aichiver.learning.topic.term_proposals import prepare_text, propose


_LOG = logging.getLogger(__name__)
_CHECKPOINT_VERSION = 2
MAX_DECISIONS = 512
MAX_DECISION_BYTES = 64 * 1_024


class TopicKeywordMatcherRuntime:
    """Operator term decisions and label-validated term proposals over a fixed profile."""

    def __init__(self, base_profile: TopicProfile, *, reference_texts: tuple[str, ...] = (),
                 checkpoint_path: Path | None = None) -> None:
        """``reference_texts``: the reference pages a term's lift is measured against; none validates no term."""
        self._base = KeywordMatcherSnapshot.from_terms(
            version="topic-keywords-v2",
            canonical_name=base_profile.canonical_name,
            aliases=base_profile.aliases,
            transliterations=base_profile.transliterations,
            approved_terms=base_profile.approved_terms,
            negative_terms=base_profile.negative_terms,
        )
        self._fixed = frozenset(
            (*self._base.primary_terms, *self._base.approved_terms, *self._base.negative_terms)
        )
        self._learned_limit = MAX_MATCHER_TERMS - len(self._fixed)
        self._learned_bytes = MAX_MATCHER_SNAPSHOT_BYTES - _text_bytes(self._fixed)
        self._decisions: dict[str, str] = {}
        self._term_evidence = TermCandidateEvidence(self._fixed, self._base.primary_terms, reference_texts)
        self._snapshot = self._base
        self._learned: tuple[str, ...] = ()
        self._checkpoint_path = None if checkpoint_path is None else Path(checkpoint_path)
        self._lock = RLock()
        self._dirty = False
        if self._checkpoint_path is not None and self._checkpoint_path.exists():
            try:
                self.refresh()
            except (OSError, ValueError, TypeError, KeyError):
                _LOG.exception(
                    "Rejecting keyword checkpoint %s; using profile-only vocabulary",
                    self._checkpoint_path,
                )
                self._checkpoint_path.rename(self._checkpoint_path.with_name(self._checkpoint_path.name + ".rejected"))

    def snapshot(self) -> KeywordMatcherSnapshot:
        """The profile's terms plus the learned ones, as used by admission and page features."""
        return self._snapshot

    def base_snapshot(self) -> KeywordMatcherSnapshot:
        """Fixed teacher definition; learned words never redefine the topic."""
        return self._base

    def observe_term_label(self, text: str, label: str) -> None:
        """First persisted classification for a Capture, from the review owner.

        Predictions and repeated/revised labels must never enter it as new observations.
        """
        if label not in {"strong", "weak", "irrelevant"}:
            raise ValueError("a categorical page label is required")
        if label == "irrelevant":
            return  # the reference pages are the background, not the pages chosen for labeling
        with self._lock:
            params = self._term_evidence.parameters
            text = prepare_text(text, params.observation_chars)
            self._term_evidence.observe(
                text, propose(text, limit=params.proposals_per_positive),
                excluded=(term for term, decision in self._decisions.items() if decision == "veto"),
            )
            self._publish()
            self._dirty = True
            self.flush()

    def review(self, term: str, decision: str) -> dict[str, object]:
        normalized = _term(term)
        if decision not in {"pin", "veto", "clear"}:
            raise ValueError("decision must be pin, veto or clear")
        if normalized in self._fixed:
            raise ValueError("edit the topic profile to change a fixed topic term")
        with self._lock:
            updated = dict(self._decisions)
            if decision == "clear":
                updated.pop(normalized, None)
            else:
                updated[normalized] = decision
            if len(updated) > MAX_DECISIONS or _text_bytes(updated) > MAX_DECISION_BYTES:
                raise ValueError("manual word decisions exceed their capacity; clear an existing decision")
            self._decisions = updated
            if decision == "veto":
                self._term_evidence.discard(normalized)
            self._publish()
            self._dirty = True
            self.flush()
        return {"term": term, "decision": decision}

    def candidates(self, limit: int = 50) -> dict[str, object]:
        with self._lock:
            return self._term_evidence.candidates(self._decisions, limit)

    def to_payload(self) -> dict[str, object]:
        with self._lock:
            return {
                "version": _CHECKPOINT_VERSION,
                "decisions": dict(sorted(self._decisions.items())),
                "term_evidence": self._term_evidence.to_payload(),
            }

    def status_snapshot(self) -> dict[str, object]:
        with self._lock:
            return {
                "decision_count": len(self._decisions),
                "learned_count": len(self._learned),
                "term_review": self._term_evidence.stats(),
            }

    def refresh(self) -> KeywordMatcherSnapshot:
        with self._lock:
            if self._checkpoint_path is not None and self._checkpoint_path.exists():
                payload = json.loads(self._checkpoint_path.read_text(encoding="utf-8"))
                if payload["version"] != _CHECKPOINT_VERSION:
                    raise ValueError("unsupported keyword checkpoint")
                decisions = {_term(term): decision for term, decision in payload["decisions"].items()}
                if any(decision not in {"pin", "veto"} for decision in decisions.values()):
                    raise ValueError("invalid manual word decision")
                current = self._term_evidence
                evidence = TermCandidateEvidence.from_payload(payload["term_evidence"], current.reference)
                if (evidence.fixed, evidence.primary, evidence.parameters) != (
                        current.fixed, current.primary, current.parameters):
                    raise ValueError("keyword checkpoint belongs to a different topic or policy")
                self._decisions, self._term_evidence, self._dirty = decisions, evidence, False
            return self._publish()

    def flush(self) -> None:
        with self._lock:
            if not self._dirty or self._checkpoint_path is None:
                return
            path = self._checkpoint_path
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(
                self.to_payload(), ensure_ascii=False,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
            atomic_replace_bytes(path, payload)
            self._dirty = False

    def _learned_terms(self) -> tuple[str, ...]:
        """Pinned terms, then those later labels validated; a veto excludes either."""
        ordered = (
            *sorted(term for term, decision in self._decisions.items() if decision == "pin"),
            *(term for term in self._term_evidence.contrasting_terms() if term not in self._decisions),
        )
        learned, size = [], 0
        for term in ordered:
            size += len(term.encode("utf-8")) + 1
            if len(learned) >= self._learned_limit or size > self._learned_bytes:
                break
            learned.append(term)
        return tuple(learned)

    def _publish(self) -> KeywordMatcherSnapshot:
        """Learned terms join the profile's approved terms; they never redefine the base."""
        learned = self._learned_terms()
        if learned != self._learned:
            self._learned = learned
            self._snapshot = replace(self._base, approved_terms=(*self._base.approved_terms, *learned))
        return self._snapshot


def _term(value: str) -> str:
    normalized = normalize_text(value, preserve_newlines=True)
    if not normalized or "\n" in normalized:
        raise ValueError("word must be nonempty and contain no line break")
    if len(normalized) > MAX_TERM_CODEPOINTS or len(normalized.encode("utf-8")) > MAX_MATCHER_TERM_BYTES:
        raise ValueError("word exceeds its size bound")
    return normalized


def _text_bytes(terms) -> int:
    return sum(len(term.encode("utf-8")) + 1 for term in terms)


__all__ = ["TopicKeywordMatcherRuntime"]
