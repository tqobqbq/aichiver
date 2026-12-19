"""Budgeted active labeling with random exploration and a positive-prediction audit."""

from __future__ import annotations

import json
import logging
import random
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from queue import Empty
from threading import Condition, Lock, Thread

import numpy as np
from sqlalchemy import func, select

from aichiver.archive.persistence import lock_get_url_state_and_latest_capture
from aichiver.authoring.llm import AuthoringProcessCancelled
from aichiver.crawl.learning.providers import PageLabelProviderClosed, PageLabelRequest
from aichiver.db.enums import LabelArm, PageLabelSource, UrlKind
from aichiver.db.models import (
    FullDomain,
    GetCapture,
    GetUrl,
    GetUrlState,
    TopicPageLabelRecord,
)
from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.learning.policy import LabelingPolicy
from aichiver.learning.topic.features import PageFeatureExtraction
from site_package_sdk import LearningPrediction

_LOG = logging.getLogger(__name__)
_MAX_WARM_PER_APEX = 3
_MAX_BROAD_WARM_PER_APEX = 2
_HIGH_WARM_PERCENTILE = 0.85
_HIGH_WARM_VALUE = 0.05


class _Ring:
    def __init__(self, size: int) -> None:
        self.values = np.empty(size)
        self.size = self.next = 0

    def add(self, value: float) -> None:
        self.values[self.next] = value
        self.next = (self.next + 1) % len(self.values)
        self.size = min(self.size + 1, len(self.values))

    def tail_probability(self, value: float, share: float) -> float:
        """Include the highest scores; distribute fractional boundary slots across ties."""
        values = self.values[:self.size]
        remaining = share * self.size - np.count_nonzero(values > value)
        if remaining <= 0.0:
            return 0.0
        return min(1.0, remaining / int(np.count_nonzero(values == value)))

    def mean(self) -> float:
        return float(self.values[:self.size].mean())


@dataclass(frozen=True, slots=True)
class _Pending:
    url_id: int
    capture_id: int
    extraction: PageFeatureExtraction
    prediction: LearningPrediction
    arm: LabelArm
    propensity: float
    apex_id: int | None = None
    warm_broad: bool = False


def _pending_priority(item: _Pending) -> tuple[int, float]:
    """Higher tuple is dispatched first and retained under backpressure."""
    if item.arm is LabelArm.RANDOM:
        return (3, 1.0)
    if item.arm is LabelArm.AUDIT:
        return (2, item.prediction.value or 0.0)
    if item.arm is LabelArm.VALUE:
        acq = item.prediction.acquisition if item.prediction.acquisition > 0.0 else (item.prediction.value or 0.0)
        return (1, acq)
    signal = max(item.prediction.percentile or 0.0, 1.0 if item.extraction.keyword_score > 0.0 else 0.0)
    return (0, signal)


class _PendingQueue:
    """Bounded priority queue protecting random exploration slots under backpressure."""

    def __init__(self, maxsize: int) -> None:
        self._maxsize = maxsize
        self._items: list[_Pending] = []

    def qsize(self) -> int:
        return len(self._items)

    def empty(self) -> bool:
        return not self._items

    def full(self) -> bool:
        return len(self._items) >= self._maxsize

    def put_or_replace(self, item: _Pending) -> tuple[bool, _Pending | None]:
        """Insert item; when full, evict a strictly lower-priority non-RANDOM item if possible."""
        if len(self._items) < self._maxsize:
            self._items.append(item)
            return True, None
        evictable = [
            (index, existing) for index, existing in enumerate(self._items)
            if existing.arm is not LabelArm.RANDOM
        ]
        if not evictable:
            return False, None
        worst_idx, worst = min(evictable, key=lambda pair: _pending_priority(pair[1]))
        if _pending_priority(item) > _pending_priority(worst):
            self._items[worst_idx] = item
            return True, worst
        return False, None

    def get_nowait(self) -> _Pending:
        if not self._items:
            raise Empty
        best_idx = max(range(len(self._items)), key=lambda i: _pending_priority(self._items[i]))
        return self._items.pop(best_idx)


class LabelSampler:
    """Bounded priority queue of selected pages, labeled under the provider's live concurrency."""

    def __init__(self, *, learning, review, sessions, provider, policy: LabelingPolicy,
                 checkpoint_path: Path, rng: random.Random | None = None) -> None:
        self.learning = learning
        self.review = review
        self.sessions = sessions
        self.provider = provider
        self.policy = policy
        self.path = checkpoint_path
        self._rng = random.Random() if rng is None else rng
        self._acq = _Ring(policy.window)
        self._wake = _Ring(policy.window)
        self._verify = _Ring(policy.window)
        self._warm_selected = 0
        self._warm_broad_selected = 0
        self._warm_pending: Counter[int | None] = Counter()
        self._warm_broad_pending = 0
        self._apex_active_counts: Counter[int] = Counter()
        self._recent_active: deque[tuple[int, int]] = deque()
        self._value_credit = 1.0
        self._apex_warm_counts: Counter[int] = Counter()
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self._warm_selected = int(saved["warm_selected"])
            self._warm_broad_selected = int(saved.get("warm_broad_selected", min(self._warm_selected, policy.warm_labels // 2)))
            self._apex_warm_counts.update({int(k): v for k, v in saved.get("apex_warm_counts", {}).items()})
        self._counts: Counter[str] = Counter()
        self._last_error: str | None = None
        self._queue = _PendingQueue(maxsize=policy.max_pending)
        self._lock = Lock()
        self._dispatch = Condition()
        self._active = 0
        self._stopping = False
        self._closed = False
        capacity = getattr(provider, "capacity", None)
        self._capacity = capacity if callable(getattr(capacity, "add_listener", None)) else None
        if self._capacity is not None:
            self._capacity.add_listener(self._on_capacity_change)
        self._thread = Thread(target=self._run, name="label-sampler", daemon=True)
        self._thread.start()

    def _on_capacity_change(self, _upstream_key: str | None = None) -> None:
        with self._dispatch:
            self._dispatch.notify_all()

    def current_rate(self) -> float:
        """Adaptive labeling rate decaying from ``policy.rate`` toward ``policy.min_rate``."""
        policy = self.policy
        if policy.min_rate >= policy.rate:
            return policy.rate
        metrics_fn = getattr(self.learning, "convergence_metrics", None)
        if metrics_fn is None:
            return policy.rate
        labels, delta_w = metrics_fn()
        if labels <= policy.warm_labels:
            return policy.rate
        excess = labels - policy.warm_labels
        time_decay = 0.5 ** (excess / policy.decay_half_labels)
        conv_boost = min(1.0, max(0.0, delta_w) / 0.15)
        progress = 1.0 - time_decay
        conv_scale = (1.0 - progress) + progress * (0.5 + 0.5 * conv_boost)
        factor = max(0.0, min(1.0, time_decay * conv_scale))
        return policy.min_rate + (policy.rate - policy.min_rate) * factor

    def offer(self, url_id: int, capture_id: int, extraction: PageFeatureExtraction,
              prediction: LearningPrediction) -> None:
        """A fetched page committed; mark it as this capture's learning page and maybe queue it."""
        if self._stopping or not extraction.has_sufficient_label_evidence:
            return
        with self.sessions() as db:
            state, latest = lock_get_url_state_and_latest_capture(db, url_id)
            if latest != capture_id or state.response_kind not in {None, UrlKind.PAGE}:
                return
            apex_id = db.scalar(
                select(FullDomain.apex_domain_id)
                .join(GetUrl, GetUrl.full_domain_id == FullDomain.id)
                .where(GetUrl.id == url_id)
            ) if hasattr(db, "scalar") else None
            state.learning_capture_id = capture_id
            db.commit()
        observe_unlabeled = getattr(self.learning, "observe_unlabeled", None)
        if observe_unlabeled is not None:
            observe_unlabeled(extraction, apex_key=apex_id, prediction=prediction)
        if extraction.label_skip_reason is not None:
            return
        with self._dispatch:
            if self._stopping:
                return
            arm, propensity, warm_broad = self._choose_with_strata(
                prediction, apex_id=apex_id, keyword_score=extraction.keyword_score,
            )
            if arm is None:
                return
            candidate = _Pending(
                url_id, capture_id, extraction, prediction, arm, propensity, apex_id, warm_broad=warm_broad,
            )
            accepted, evicted = self._queue.put_or_replace(candidate)
            if not accepted:
                with self._lock:
                    self._counts["dropped_full"] += 1
                return
            with self._lock:
                if evicted is not None:
                    self._counts["dropped_full"] += 1
                    if evicted.arm is LabelArm.WARM:
                        self._release_warm_pending(evicted)
                self._counts[f"selected_{arm.name.lower()}"] += 1
                if arm is LabelArm.WARM:
                    self._warm_pending[apex_id] += 1
                    if warm_broad:
                        self._warm_broad_pending += 1
            self._dispatch.notify_all()

    def _release_warm_pending(self, pending: _Pending) -> None:
        self._warm_pending[pending.apex_id] -= 1
        if not self._warm_pending[pending.apex_id]:
            del self._warm_pending[pending.apex_id]
        if pending.warm_broad:
            self._warm_broad_pending = max(0, self._warm_broad_pending - 1)

    def _choose(
        self,
        prediction: LearningPrediction,
        *,
        apex_id: int | None = None,
    ) -> tuple[LabelArm | None, float]:
        arm, propensity, _ = self._choose_with_strata(prediction, apex_id=apex_id)
        return arm, propensity

    def _choose_with_strata(
        self,
        prediction: LearningPrediction,
        *,
        apex_id: int | None = None,
        keyword_score: float = 0.0,
    ) -> tuple[LabelArm | None, float, bool]:
        policy = self.policy
        eff_rate = self.current_rate()
        draw = self._rng.random()
        acq = prediction.acquisition if prediction.acquisition > 0.0 else prediction.value
        wake = prediction.disagreement >= policy.disagreement_wakeup
        with self._lock:
            self._counts["offered"] += 1
            offered = self._counts["offered"]
            while self._recent_active and self._recent_active[0][0] <= offered - policy.window:
                _, expired = self._recent_active.popleft()
                self._apex_active_counts[expired] -= 1
                if not self._apex_active_counts[expired]:
                    del self._apex_active_counts[expired]
            random_share = policy.random * eff_rate if prediction.available else 0.0
            value_share = policy.value * eff_rate
            if prediction.available:
                self._acq.add(acq)
                self._wake.add(float(wake))
                self._verify.add(float(prediction.verify))
                self._value_credit = min(max(1.0, value_share * policy.window), self._value_credit + value_share)
            if draw < random_share:
                return LabelArm.RANDOM, random_share, False
            warm_total = self._warm_selected + self._warm_pending.total()
            if warm_total < policy.warm_labels:
                apex_warm = 0 if apex_id is None else self._apex_warm_counts[apex_id] + self._warm_pending[apex_id]
                if not prediction.available:
                    if apex_id is None or apex_warm < _MAX_WARM_PER_APEX:
                        return LabelArm.WARM, 1.0 - random_share, False
                else:
                    high_signal = (
                        keyword_score > 0.0
                        or (prediction.percentile or 0.0) >= _HIGH_WARM_PERCENTILE
                        or prediction.value >= _HIGH_WARM_VALUE
                    )
                    broad_cap = policy.warm_labels // 2
                    broad_used = self._warm_broad_selected + self._warm_broad_pending
                    high_used = warm_total - broad_used
                    high_cap = policy.warm_labels - broad_cap
                    if high_signal and high_used < high_cap and (apex_id is None or apex_warm < _MAX_WARM_PER_APEX):
                        return LabelArm.WARM, 1.0 - random_share, False
                    if broad_used < broad_cap and (apex_id is None or apex_warm < _MAX_BROAD_WARM_PER_APEX):
                        return LabelArm.WARM, 1.0 - random_share, True
            if not prediction.available:
                return None, 0.0, False
            reserved = random_share
            if prediction.verify:
                audit = min(1.0 - reserved, policy.audit * eff_rate / self._verify.mean())
                reserved += audit
                if draw < reserved:
                    return LabelArm.AUDIT, audit, False
            if not value_share or self._value_credit < 1.0:
                return None, 0.0, False
            if apex_id is not None and self._apex_active_counts[apex_id] >= policy.max_active_per_apex:
                return None, 0.0, False
            if wake or self._acq.size >= min(100, policy.window):
                prob = self._acq.tail_probability(acq, value_share) if self._acq.size >= min(100, policy.window) else 0.0
                if wake:
                    wake_count = int(np.count_nonzero(self._wake.values[:self._wake.size] >= 1.0))
                    window_n = max(self._acq.size, self._wake.size, 1)
                    wake_prob = min(1.0, (value_share * window_n) / wake_count) if wake_count > 0 else 1.0
                    prob = max(prob, wake_prob)
                active = min(1.0 - reserved, prob)
                if draw < reserved + active:
                    self._value_credit -= 1.0
                    if apex_id is not None:
                        self._apex_active_counts[apex_id] += 1
                        self._recent_active.append((offered, apex_id))
                    if wake:
                        self._counts["wakeup_disagreement"] += 1
                    return LabelArm.VALUE, active, False
            return None, 0.0, False

    def _run(self) -> None:
        workers: set[Thread] = set()
        while True:
            with self._dispatch:
                self._dispatch.wait_for(lambda: self._stopping or not self._queue.empty())
                if self._stopping:
                    break
            workers = {worker for worker in workers if worker.is_alive()}
            try:
                limit = self.provider.concurrency_limit()
            except Exception as exc:  # noqa: BLE001
                self._failed("scheduling", exc)
                limit = 0
            with self._dispatch:
                if len(workers) >= limit:
                    self._dispatch.wait(timeout=0.5 if limit == 0 else 0.1)
                    continue
                if self._stopping:
                    break
                try:
                    pending = self._queue.get_nowait()
                except Empty:
                    continue
            worker = Thread(target=self._label, args=(pending,), name="page-label", daemon=True)
            workers.add(worker)
            worker.start()
        # Queued pages are lossable; a stopped provider may never grant another slot.
        while True:
            with self._dispatch:
                try:
                    pending = self._queue.get_nowait()
                except Empty:
                    break
            self._finish(pending, "shutdown", persisted=False)
        for worker in workers:
            worker.join()

    def _label(self, pending: _Pending) -> None:
        with self._dispatch:
            self._active += 1
        outcome, persisted = "failed", False
        discovery = None
        try:
            if reason := self._skip_reason(pending):
                outcome = reason
                return
            decision = self.provider.label(PageLabelRequest(
                pending.url_id, pending.extraction, automatic=True, capture_id=pending.capture_id,
            ))
            if self._stopping:
                decision.record_outcome(outcome="discarded", reason="shutdown_before_persistence")
                outcome = "shutdown"
                return
            with self.sessions() as db:
                row = self.review.record_page_label(
                    db, url_id=pending.url_id, decision=decision, features=pending.extraction,
                    expected_capture_id=pending.capture_id, arm=pending.arm, propensity=pending.propensity,
                )
            persisted = row is not None
            outcome = decision.label.value if persisted else "not_persisted"
            discovery = decision.discovery.value if persisted else None
        except AuthoringProcessCancelled:
            outcome = "shutdown" if self._stopping else "cancelled"
        except Exception as exc:  # noqa: BLE001
            # Refusal, stale capture and provider failure never mean irrelevant.
            if self._stopping and isinstance(exc, PageLabelProviderClosed):
                outcome = "shutdown"
            else:
                self._failed("label", exc)
                _LOG.exception("automatic page label unavailable")
        finally:
            self._finish(pending, outcome, persisted=persisted, discovery=discovery)
            with self._dispatch:
                self._active -= 1
                self._dispatch.notify_all()

    def _finish(self, pending: _Pending, outcome: str, *, persisted: bool, discovery: str | None = None) -> None:
        with self._lock:
            self._counts[f"outcome_{outcome}"] += 1
            if pending.arm is LabelArm.WARM:
                self._release_warm_pending(pending)
                if persisted:
                    self._warm_selected += 1
                    if pending.warm_broad:
                        self._warm_broad_selected += 1
                    if pending.apex_id is not None:
                        self._apex_warm_counts[pending.apex_id] += 1
                    self._flush()
        self._log(pending, outcome, discovery)

    def _skip_reason(self, pending: _Pending) -> str | None:
        latest = select(func.max(GetCapture.id)).where(GetCapture.url_id == pending.url_id).scalar_subquery()
        human_label = select(TopicPageLabelRecord.url_id).where(
            TopicPageLabelRecord.url_id == pending.url_id,
            TopicPageLabelRecord.capture_id == pending.capture_id,
            TopicPageLabelRecord.source == PageLabelSource.HUMAN,
        ).exists()
        with self.sessions() as db:
            current = db.execute(select(human_label).select_from(GetUrlState).where(
                GetUrlState.url_id == pending.url_id,
                GetUrlState.learning_capture_id == pending.capture_id,
                GetUrlState.response_kind.is_(None) | (GetUrlState.response_kind == UrlKind.PAGE),
                latest == pending.capture_id,
            )).scalar_one_or_none()
        if current is None:
            return "stale"
        return "human_label_current" if current else None

    def _log(self, pending: _Pending, outcome: str, discovery: str | None) -> None:
        prediction = pending.prediction
        try:
            self.learning.append_log("label-decisions.jsonl", {
                "url_id": pending.url_id, "capture_id": pending.capture_id, "arm": pending.arm.name.lower(),
                "propensity": pending.propensity, "value": prediction.value,
                "strong": prediction.strong, "discovery": prediction.discovery,
                "percentile": prediction.percentile, "acquisition": prediction.acquisition,
                "disagreement": prediction.disagreement, "outcome": outcome, "discovery_outcome": discovery,
            })
        except Exception:  # noqa: BLE001
            _LOG.exception("label decision log failed")

    def _failed(self, kind: str, exc: Exception) -> None:
        with self._lock:
            self._counts[f"{kind}_failures"] += 1
            self._last_error = f"{kind}: {type(exc).__name__}"

    def _flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "warm_selected": self._warm_selected,
            "warm_broad_selected": self._warm_broad_selected,
            "apex_warm_counts": dict(self._apex_warm_counts),
        }
        atomic_replace_bytes(self.path, json.dumps(payload).encode("utf-8"))

    def status_snapshot(self) -> dict[str, object]:
        with self._dispatch:
            active = self._active
            pending = self._queue.qsize()
        eff_rate = self.current_rate()
        with self._lock:
            return {
                "state": "stopped" if self._stopping else "ready",
                "rate": self.policy.rate,
                "min_rate": self.policy.min_rate,
                "current_rate": round(eff_rate, 6),
                "warm_selected": self._warm_selected + self._warm_pending.total(),
                "warm_labels": self.policy.warm_labels,
                "counts": dict(self._counts),
                "last_error": self._last_error,
                "pending_labels": pending,
                "pending_label_limit": self.policy.max_pending,
                "active_labels": active,
            }

    def request_stop(self) -> None:
        """Stop accepting pages and queued label calls before provider cancellation."""
        with self._dispatch:
            self._stopping = True
            self._dispatch.notify_all()

    def close(self) -> None:
        self.request_stop()
        if self._closed:
            return
        self._closed = True
        if self._capacity is not None:
            remove = getattr(self._capacity, "remove_listener", None)
            if callable(remove):
                remove(self._on_capacity_change)
        # The application cancels the provider after request_stop, before joining us.
        self._thread.join()


__all__ = ["LabelSampler"]
