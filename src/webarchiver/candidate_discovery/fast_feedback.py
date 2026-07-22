from __future__ import annotations

import random
from collections import deque
from threading import RLock
from typing import Iterable

from webarchiver.candidate_discovery.config import UrlFilterPolicy
from webarchiver.candidate_discovery.types import UrlCandidate


def fast_feedback_weight(candidate: UrlCandidate, *, policy: UrlFilterPolicy) -> float:
    """Reservoir weight for one admitted candidate.

    Floor 1.0 keeps probabilistically-admitted low-score URLs reachable. With
    uncertainty weighting on (graft P4, default off), the weight is scaled by
    ``1 + uncertainty/100`` so the fixed per-page training budget skews toward
    the candidates the model is least sure about (active learning)."""
    weight = max(1.0, float(candidate.score.priority_score))
    if policy.fast_feedback_uncertainty_weighting:
        weight *= 1.0 + max(0, candidate.score.uncertainty_score) / 100.0
    return weight


def choose_fast_feedback(
    admitted: Iterable[UrlCandidate],
    *,
    policy: UrlFilterPolicy,
    rng: random.Random,
) -> UrlCandidate | None:
    """Pick at most one admitted HTML candidate per page for fast-feedback training.

    k=1 weighted reservoir (Chao). The weight floor of 1.0 keeps probabilistically
    admitted low-score URLs reachable; a min-score filter here would reintroduce
    censored training, so there is none by design.
    """
    if rng.random() >= policy.fast_feedback_probability:
        return None
    selected: UrlCandidate | None = None
    total = 0.0
    for candidate in admitted:
        if candidate.url_id is None or not candidate.score.feature_vector:
            continue
        # Only extracted resource nodes are assets.  An ordinary anchor is a
        # topic candidate even when its target happens to end in ``.js`` or
        # another suffix; inspecting that URL here would leak fetch identity
        # back into the learning sample selection.
        if candidate.source_selector != "a[href]":
            continue
        weight = fast_feedback_weight(candidate, policy=policy)
        total += weight
        if rng.random() < weight / total:
            selected = candidate
    return selected


class FastFeedbackLane:
    """Process-local jump-the-queue lane of url ids awaiting a fast fetch.

    Volatile by design: on crash the ids survive in `urls` and are fetched
    through the normal queue later, just without training.
    """

    def __init__(self, *, capacity: int = 256) -> None:
        self._capacity = capacity
        self._ids: deque[int] = deque()
        self._members: set[int] = set()
        self._lock = RLock()

    def push(self, url_id: int) -> bool:
        with self._lock:
            if url_id in self._members or len(self._ids) >= self._capacity:
                return False
            self._ids.append(url_id)
            self._members.add(url_id)
            return True

    def pop(self) -> int | None:
        with self._lock:
            if not self._ids:
                return None
            url_id = self._ids.popleft()
            self._members.discard(url_id)
            return url_id

    def size(self) -> int:
        with self._lock:
            return len(self._ids)

    def clear(self) -> None:
        with self._lock:
            self._ids.clear()
            self._members.clear()


FAST_LANE = FastFeedbackLane()
