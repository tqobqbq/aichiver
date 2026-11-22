"""Published word snapshots and the current, checkpointed streaming lexicon."""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from pathlib import Path
from threading import RLock

from aichiver.keyword_matcher import (
    KeywordMatcherSnapshot,
    MAX_MATCHER_SNAPSHOT_BYTES, MAX_MATCHER_TERMS,
)
from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.learning.topic.profile import TopicProfile
from aichiver.learning.topic.streaming_lexicon import (
    LexiconParameters, Probabilities, StreamingLexicon,
)
from aichiver.learning.topic.term_evidence import TermCandidateEvidence
from aichiver.learning.topic.term_proposals import prepare_text, propose
from aichiver.extract.primitives.lexical import normalize_text


_LOG = logging.getLogger(__name__)


class TopicKeywordMatcherRuntime:
    """Neutral word learning and separately validated topic-term proposals."""

    def __init__(
        self,
        base_profile: TopicProfile,
        *,
        checkpoint_path: Path | None = None,
        parameters: LexiconParameters | None = None,
    ) -> None:
        self._base = KeywordMatcherSnapshot.from_terms(
            version="topic-keywords-v2",
            canonical_name=base_profile.canonical_name,
            aliases=base_profile.aliases,
            transliterations=base_profile.transliterations,
            approved_terms=base_profile.approved_terms,
            negative_terms=base_profile.negative_terms,
        )
        fixed = (*self._base.primary_terms, *self._base.approved_terms, *self._base.negative_terms)
        params = parameters or LexiconParameters()
        self._parameters = replace(
            params,
            active_limit=min(params.active_limit, MAX_MATCHER_TERMS - len(fixed)),
            active_bytes=min(params.active_bytes, MAX_MATCHER_SNAPSHOT_BYTES - sum(len(term.encode("utf-8")) + 1 for term in fixed)),
        )
        self._anchors = {
            **{term: 2.0 for term in (*self._base.primary_terms, *self._base.approved_terms)},
            **{term: -2.0 for term in self._base.negative_terms},
        }
        self._lexicon = StreamingLexicon(self._parameters, anchor_scores=self._anchors)
        self._term_evidence = TermCandidateEvidence(self._anchors)
        self._snapshot = self._base
        self._checkpoint_path = None if checkpoint_path is None else Path(checkpoint_path)
        self._lock = RLock()
        self._dirty = False
        if self._checkpoint_path is not None and self._checkpoint_path.exists():
            try:
                self.refresh()
            except (OSError, ValueError, TypeError, KeyError):
                _LOG.exception(
                    "Rejecting streaming lexicon checkpoint %s; using profile-only vocabulary",
                    self._checkpoint_path,
                )
                self._checkpoint_path.rename(self._checkpoint_path.with_name(self._checkpoint_path.name + ".rejected"))

    def snapshot(self) -> KeywordMatcherSnapshot:
        return self._snapshot

    def base_snapshot(self) -> KeywordMatcherSnapshot:
        """Fixed teacher definition; learned words never redefine the topic."""
        return self._base

    def observe(
        self, text: str, probabilities: Probabilities, *, labeled: bool = False, weight: float = 1.0,
    ) -> None:
        with self._lock:
            self._lexicon.observe(text, probabilities, labeled=labeled, weight=weight)
            self._publish()
            self._dirty = True

    def observe_term_label(self, text: str, label: str) -> None:
        """First persisted classification for a Capture, from the review owner.

        This entry point is independent of fast word/model updates. Predictions
        and repeated/revised labels must never enter it as new observations.
        """
        if label not in {"strong", "weak", "irrelevant"}:
            raise ValueError("a categorical page label is required")
        with self._lock:
            params = self._term_evidence.parameters
            text = prepare_text(text, params.observation_chars)
            positive = label != "irrelevant"
            offers = propose(text, limit=params.proposals_per_positive) if positive else ()
            self._term_evidence.observe(
                text, positive=positive, proposals=offers,
                excluded=(term for term, decision in self._lexicon.decisions.items() if decision == "veto"),
            )
            self._dirty = True
            self.flush()

    def review(self, term: str, decision: str) -> dict[str, object]:
        with self._lock:
            self._lexicon.review(term, decision)
            if decision == "veto":
                self._term_evidence.discard(normalize_text(term, preserve_newlines=True))
            self._publish()
            self._dirty = True
            self.flush()
        return {"term": term, "decision": decision}

    def candidates(self, limit: int = 50) -> dict[str, object]:
        with self._lock:
            return self._term_evidence.candidates(self._lexicon.decisions, limit)

    def to_payload(self) -> dict[str, object]:
        with self._lock:
            return {**self._lexicon.to_payload(), "term_evidence": self._term_evidence.to_payload()}

    def status_snapshot(self) -> dict[str, object]:
        with self._lock:
            return {**self._lexicon.status_snapshot(), "term_review": self._term_evidence.stats()}

    def refresh(self) -> KeywordMatcherSnapshot:
        with self._lock:
            if self._checkpoint_path is not None and self._checkpoint_path.exists():
                maximum = self._parameters.candidate_bytes * 12 + self._parameters.decision_bytes * 4
                if self._checkpoint_path.stat().st_size > maximum:
                    raise ValueError("streaming lexicon checkpoint exceeds its size limit")
                payload = json.loads(self._checkpoint_path.read_text(encoding="utf-8"))
                lexicon = StreamingLexicon.from_payload(payload)
                if lexicon.parameters != self._parameters or lexicon.anchors != self._anchors:
                    raise ValueError("streaming lexicon checkpoint belongs to a different topic or policy")
                # Earlier word statistics sampled proposals and included soft
                # predictions. None of them can be converted into future counts.
                evidence = (TermCandidateEvidence.from_payload(payload["term_evidence"])
                            if "term_evidence" in payload else TermCandidateEvidence(self._anchors))
                if evidence.fixed != tuple(sorted(self._anchors)) or evidence.parameters != self._term_evidence.parameters:
                    raise ValueError("term evidence checkpoint belongs to a different topic or policy")
                self._lexicon = lexicon
                self._term_evidence = evidence
                self._dirty = False
            snapshot = self._publish()
        return snapshot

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

    def _publish(self) -> KeywordMatcherSnapshot:
        terms = self._lexicon.active_terms()
        current = self.snapshot()
        if current.domain_terms == terms:
            return current
        snapshot = replace(self._base, domain_terms=terms)
        self._snapshot = snapshot
        return snapshot


__all__ = ["TopicKeywordMatcherRuntime"]
