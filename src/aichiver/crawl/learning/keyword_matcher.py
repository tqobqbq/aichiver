"""Published word snapshots and the current, checkpointed streaming lexicon."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from threading import RLock

from aichiver.keyword_matcher import (
    AtomicKeywordMatcher, KeywordMatcherSnapshot,
    MAX_MATCHER_SNAPSHOT_BYTES, MAX_MATCHER_TERMS,
)
from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.learning.topic.profile import TopicProfile
from aichiver.learning.topic.streaming_lexicon import (
    LexiconParameters, LexiconPrediction, Probabilities, StreamingLexicon,
)


class TopicKeywordMatcherRuntime:
    """Readers take immutable snapshots; only fast feedback changes statistics."""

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
        self._matcher = AtomicKeywordMatcher(self._base)
        self._checkpoint_path = None if checkpoint_path is None else Path(checkpoint_path)
        self._lock = RLock()
        self._dirty = False
        self._terms_changed: Callable[[tuple[str, ...], tuple[str, ...]], None] | None = None
        if self._checkpoint_path is not None and self._checkpoint_path.exists():
            self.refresh()

    def snapshot(self) -> KeywordMatcherSnapshot:
        return self._matcher.snapshot()

    def base_snapshot(self) -> KeywordMatcherSnapshot:
        """Fixed teacher definition; learned words never redefine the topic."""
        return self._base

    def bind_terms_changed(
        self, callback: Callable[[tuple[str, ...], tuple[str, ...]], None],
    ) -> None:
        self._terms_changed = callback

    def observe(
        self, text: str, probabilities: Probabilities, *, labeled: bool = False, weight: float = 1.0,
    ) -> None:
        with self._lock:
            previous = self.snapshot().domain_terms
            self._lexicon.observe(text, probabilities, labeled=labeled, weight=weight)
            self._publish()
            self._dirty = True
        self._notify_terms_changed(previous)

    def fuse(self, probabilities: Probabilities, text: str) -> LexiconPrediction:
        with self._lock:
            return self._lexicon.fuse(probabilities, text)

    def fuse_terms(self, probabilities: Probabilities, terms: Iterable[str]) -> LexiconPrediction:
        with self._lock:
            return self._lexicon.fuse_terms(probabilities, terms)

    def update_fusion(
        self, prediction: LexiconPrediction, target: Probabilities, *, weight: float = 1.0,
    ) -> None:
        with self._lock:
            self._lexicon.update_fusion(prediction, target, weight=weight)
            self._dirty = True

    def review(self, term: str, decision: str) -> dict[str, object]:
        with self._lock:
            previous = self.snapshot().domain_terms
            self._lexicon.review(term, decision)
            self._publish()
            self._dirty = True
            self.flush()
        self._notify_terms_changed(previous)
        return {"term": term, "decision": decision}

    def candidates(self, limit: int = 50) -> list[dict[str, object]]:
        with self._lock:
            return self._lexicon.candidates(limit)

    def to_payload(self) -> dict[str, object]:
        with self._lock:
            return self._lexicon.to_payload()

    def status_snapshot(self) -> dict[str, object]:
        with self._lock:
            return self._lexicon.status_snapshot()

    def refresh(self) -> KeywordMatcherSnapshot:
        with self._lock:
            previous = self.snapshot().domain_terms
            if self._checkpoint_path is not None and self._checkpoint_path.exists():
                maximum = self._parameters.candidate_bytes * 12 + self._parameters.decision_bytes * 4
                if self._checkpoint_path.stat().st_size > maximum:
                    raise ValueError("streaming lexicon checkpoint exceeds its size limit")
                payload = json.loads(self._checkpoint_path.read_text(encoding="utf-8"))
                lexicon = StreamingLexicon.from_payload(payload)
                if lexicon.parameters != self._parameters or lexicon.anchors != self._anchors:
                    raise ValueError("streaming lexicon checkpoint belongs to a different topic or policy")
                self._lexicon = lexicon
                self._dirty = False
            snapshot = self._publish()
        self._notify_terms_changed(previous)
        return snapshot

    def flush(self) -> None:
        with self._lock:
            if not self._dirty or self._checkpoint_path is None:
                return
            path = self._checkpoint_path
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(
                self._lexicon.to_payload(), ensure_ascii=False,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
            atomic_replace_bytes(path, payload)
            self._dirty = False

    def _publish(self) -> KeywordMatcherSnapshot:
        snapshot = replace(self._base, domain_terms=self._lexicon.active_terms())
        self._matcher.replace(snapshot)
        return snapshot

    def _notify_terms_changed(self, previous: tuple[str, ...]) -> None:
        # Model prediction locks runtime -> lexicon; callbacks must not hold
        # the lexicon lock while entering the model runtime in reverse order.
        current = self.snapshot().domain_terms
        callback = self._terms_changed
        if callback is not None and previous != current:
            callback(previous, current)


__all__ = ["TopicKeywordMatcherRuntime"]
