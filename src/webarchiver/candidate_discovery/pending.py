from __future__ import annotations

import math
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import count
from threading import RLock
from typing import Iterable

from webarchiver.candidate_discovery.config import UrlFilterPolicy, cached_url_filter_policy
from webarchiver.candidate_discovery.types import SparseFeatureVector


@dataclass(slots=True)
class PendingTrainingFeature:
    url_id: int
    attempt_id: int
    created_at: datetime
    x: SparseFeatureVector
    served_expected_reward: float | None = None
    served_confidence: float | None = None


class PendingTrainingFeatureCache:
    """In-memory features awaiting a fast-feedback fetch; lossable by design."""

    def __init__(self, *, policy: UrlFilterPolicy | None = None) -> None:
        self.policy = policy or cached_url_filter_policy()
        self._rows: OrderedDict[int, PendingTrainingFeature] = OrderedDict()
        self._attempt_ids = count(1)
        self._lock = RLock()

    def put(
        self,
        url_id: int,
        *,
        x: Iterable[int],
        served_expected_reward: float | None = None,
        served_confidence: float | None = None,
    ) -> PendingTrainingFeature | None:
        now = datetime.now(UTC)
        features = _feature_vector(x)
        expected_reward = _optional_unit(served_expected_reward, "served_expected_reward")
        confidence = _optional_unit(served_confidence, "served_confidence")
        with self._lock:
            self._evict_expired(now)
            if url_id in self._rows:
                return None
            self._evict_global_if_needed()
            row = PendingTrainingFeature(
                url_id=url_id,
                attempt_id=next(self._attempt_ids),
                created_at=now,
                x=features,
                served_expected_reward=expected_reward,
                served_confidence=confidence,
            )
            self._rows[url_id] = row
            return row

    def attempt_id(self, url_id: int) -> int | None:
        with self._lock:
            self._evict_expired(datetime.now(UTC))
            row = self._rows.get(url_id)
            return row.attempt_id if row is not None else None

    def pop(self, url_id: int, *, attempt_id: int | None = None) -> PendingTrainingFeature | None:
        with self._lock:
            self._evict_expired(datetime.now(UTC))
            row = self._rows.get(url_id)
            if row is None or (attempt_id is not None and row.attempt_id != attempt_id):
                return None
            return self._rows.pop(url_id, None)

    def discard(self, url_id: int, *, attempt_id: int | None = None) -> None:
        with self._lock:
            row = self._rows.get(url_id)
            if row is not None and (attempt_id is None or row.attempt_id == attempt_id):
                self._rows.pop(url_id, None)

    def size(self) -> int:
        with self._lock:
            self._evict_expired(datetime.now(UTC))
            return len(self._rows)

    def clear(self) -> None:
        """Drop every volatile snapshot during a frontier reset."""

        with self._lock:
            self._rows.clear()

    def _evict_expired(self, now: datetime) -> None:
        cutoff = now - timedelta(seconds=self.policy.pending_training_ttl_seconds)
        expired = [url_id for url_id, row in self._rows.items() if row.created_at < cutoff]
        for url_id in expired:
            self._rows.pop(url_id, None)

    def _evict_global_if_needed(self) -> None:
        while len(self._rows) >= self.policy.max_pending_training_features:
            self._rows.popitem(last=False)


PENDING_TRAINING_FEATURES = PendingTrainingFeatureCache()


def _feature_vector(values: Iterable[int]) -> SparseFeatureVector:
    features: set[int] = set()
    for value in values:
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError("pending feature indices must be integers")
        features.add(value)
    return tuple(sorted(features))


def _optional_unit(value: float | None, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    result = float(value)
    if not math.isfinite(result) or not 0.0 <= result <= 1.0:
        raise ValueError(f"{name} must be in [0, 1]")
    return result
