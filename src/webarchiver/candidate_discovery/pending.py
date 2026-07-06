from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from threading import RLock
from typing import Iterable

from webarchiver.candidate_discovery.config import UrlFilterPolicy, cached_url_filter_policy
from webarchiver.candidate_discovery.types import SparseFeatureVector


@dataclass(slots=True)
class PendingTrainingFeature:
    url_id: int
    apex_domain_id: int | None
    created_at: datetime
    x: SparseFeatureVector


class PendingTrainingFeatureCache:
    """In-memory features awaiting a fast-feedback fetch; lossable by design."""

    def __init__(self, *, policy: UrlFilterPolicy | None = None) -> None:
        self.policy = policy or cached_url_filter_policy()
        self._rows: OrderedDict[int, PendingTrainingFeature] = OrderedDict()
        self._lock = RLock()

    def put(self, url_id: int, *, apex_domain_id: int | None, x: Iterable[int]) -> None:
        now = datetime.now(UTC)
        with self._lock:
            self._evict_expired(now)
            self._rows.pop(url_id, None)
            self._evict_domain_if_needed(apex_domain_id)
            self._evict_global_if_needed()
            self._rows[url_id] = PendingTrainingFeature(
                url_id=url_id,
                apex_domain_id=apex_domain_id,
                created_at=now,
                x=tuple(sorted({int(index) for index in x})),
            )

    def pop(self, url_id: int) -> PendingTrainingFeature | None:
        with self._lock:
            self._evict_expired(datetime.now(UTC))
            return self._rows.pop(url_id, None)

    def discard(self, url_id: int) -> None:
        with self._lock:
            self._rows.pop(url_id, None)

    def size(self) -> int:
        with self._lock:
            self._evict_expired(datetime.now(UTC))
            return len(self._rows)

    def _evict_expired(self, now: datetime) -> None:
        cutoff = now - timedelta(seconds=self.policy.pending_training_ttl_seconds)
        expired = [url_id for url_id, row in self._rows.items() if row.created_at < cutoff]
        for url_id in expired:
            self._rows.pop(url_id, None)

    def _evict_global_if_needed(self) -> None:
        while len(self._rows) >= self.policy.max_pending_training_features:
            self._rows.popitem(last=False)

    def _evict_domain_if_needed(self, apex_domain_id: int | None) -> None:
        if apex_domain_id is None:
            return
        counts = Counter(row.apex_domain_id for row in self._rows.values())
        while counts.get(apex_domain_id, 0) >= self.policy.pending_training_per_domain:
            for url_id, row in list(self._rows.items()):
                if row.apex_domain_id == apex_domain_id:
                    self._rows.pop(url_id, None)
                    counts[apex_domain_id] -= 1
                    break
            else:
                break


PENDING_TRAINING_FEATURES = PendingTrainingFeatureCache()
