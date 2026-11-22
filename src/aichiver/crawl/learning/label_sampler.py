"""Choose about ``rate`` of fetched pages for asynchronous LLM labeling.

Arms, checked in order: warm-up (the first labels), epistemic (highest label
information), value (highest predicted relevance), random, and audit (a
second check of likely positives). Every label keeps its arm and inclusion
propensity so evaluation can reweight the biased arms.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import json
import logging
from pathlib import Path
from queue import Empty, Full, Queue
import random
from threading import Condition, Lock, Thread

import numpy as np
from sqlalchemy import func, select

from site_package_sdk import LearningPrediction

from aichiver.archive.persistence import lock_get_url_state_and_latest_capture
from aichiver.crawl.learning.providers import PageLabelProviderClosed, PageLabelRequest
from aichiver.db.enums import LabelArm, PageLabelSource, UrlKind
from aichiver.db.models import GetCapture, GetUrlState, TopicPageLabelRecord
from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.infra.process.tree import AuthoringProcessCancelled
from aichiver.learning.policy import LabelingPolicy
from aichiver.learning.topic.features import PageFeatureExtraction

_LOG = logging.getLogger(__name__)


class _Ring:
    def __init__(self, size: int) -> None:
        self.values = np.empty(size)
        self.size = self.next = 0

    def add(self, value: float) -> None:
        self.values[self.next] = value
        self.next = (self.next + 1) % len(self.values)
        self.size = min(self.size + 1, len(self.values))

    def quantile(self, q: float) -> float:
        return float(np.quantile(self.values[:self.size], q))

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


class LabelSampler:
    """Bounded FIFO of selected pages, labeled under the provider's live concurrency."""

    def __init__(self, *, learning, review, sessions, provider, policy: LabelingPolicy,
                 checkpoint_path: Path, rng: random.Random | None = None) -> None:
        self.learning = learning
        self.review = review
        self.sessions = sessions
        self.provider = provider
        self.policy = policy
        self.path = checkpoint_path
        self._rng = random.Random() if rng is None else rng
        self._information = _Ring(policy.window)
        self._value = _Ring(policy.window)
        self._verify = _Ring(policy.window)
        self._warm_selected = 0
        if self.path.exists():
            self._warm_selected = int(json.loads(self.path.read_text(encoding="utf-8"))["warm_selected"])
        self._counts: Counter[str] = Counter()
        self._last_error: str | None = None
        self._queue: Queue[_Pending] = Queue(maxsize=policy.max_pending)
        self._lock = Lock()
        self._dispatch = Condition()
        self._active = 0
        self._stopping = False
        self._closed = False
        self._thread = Thread(target=self._run, name="label-sampler", daemon=True)
        self._thread.start()

    def offer(self, url_id: int, capture_id: int, extraction: PageFeatureExtraction,
              prediction: LearningPrediction) -> None:
        """A fetched page committed; mark it as this capture's learning page and maybe queue it."""
        if self._stopping or not extraction.has_sufficient_label_evidence:
            return
        with self.sessions() as db:
            state, latest = lock_get_url_state_and_latest_capture(db, url_id)
            if latest != capture_id or state.response_kind not in {None, UrlKind.PAGE}:
                return
            state.learning_capture_id = capture_id
            db.commit()
        if extraction.label_skip_reason is not None:
            return
        arm, propensity = self._choose(prediction)
        if arm is None:
            return
        with self._dispatch:
            if self._stopping:
                return
            try:
                self._queue.put_nowait(_Pending(url_id, capture_id, extraction, prediction, arm, propensity))
            except Full:
                with self._lock:
                    self._counts["dropped_full"] += 1
                return
            with self._lock:
                self._counts[f"selected_{arm.name.lower()}"] += 1
                if arm is LabelArm.WARM:
                    self._warm_selected += 1
                    self._flush()
            self._dispatch.notify_all()

    def _choose(self, prediction: LearningPrediction) -> tuple[LabelArm | None, float]:
        policy, draw = self.policy, self._rng.random()
        with self._lock:
            self._counts["offered"] += 1
            ready, epistemic = prediction.percentile is not None, False
            if ready:
                self._information.add(prediction.information)
                epistemic = self._full(self._information) and (
                    prediction.information >= self._information.quantile(1 - policy.epistemic * policy.rate))
                if not epistemic:
                    # Only pages the epistemic arm passes over fill the value window,
                    # so the overlap of the two arms does not shrink the value share.
                    self._value.add(prediction.value)
            if prediction.available:
                self._verify.add(float(prediction.verify))
            if self._warm_selected < policy.warm_labels:
                return LabelArm.WARM, 1.0
            if not prediction.available:
                return None, 0.0
            if epistemic:
                return LabelArm.EPISTEMIC, 1.0
            if ready and self._full(self._value) and (
                    prediction.value >= self._value.quantile(1 - policy.value * policy.rate)):
                return LabelArm.VALUE, 1.0
            random_share = policy.random * policy.rate
            if draw < random_share:
                return LabelArm.RANDOM, random_share
            if prediction.verify:
                audit = min(1.0, policy.audit * policy.rate / max(self._verify.mean(), 1e-3))
                if self._rng.random() < audit:
                    return LabelArm.AUDIT, audit
        return None, 0.0

    def _full(self, ring: _Ring) -> bool:
        return ring.size >= min(100, self.policy.window)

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
            except Exception as exc:
                self._failed("scheduling", exc)
                limit = 0
            with self._dispatch:
                if len(workers) >= limit:
                    self._dispatch.wait(timeout=0.5 if limit == 0 else 0.1)
                    continue
            pending = self._queue.get_nowait()
            if self._stopping:
                self._finish(pending, "shutdown", persisted=False)
                break
            worker = Thread(target=self._label, args=(pending,), name="page-label", daemon=True)
            workers.add(worker)
            worker.start()
        # Queued pages are lossable; a stopped provider may never grant another slot.
        while True:
            try:
                self._finish(self._queue.get_nowait(), "shutdown", persisted=False)
            except Empty:
                break
        for worker in workers:
            worker.join()

    def _label(self, pending: _Pending) -> None:
        with self._dispatch:
            self._active += 1
        outcome, persisted = "failed", False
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
        except Exception as exc:
            # Refusal, stale capture and provider failure never mean irrelevant.
            if not (self._stopping and isinstance(exc, (AuthoringProcessCancelled, PageLabelProviderClosed))):
                self._failed("label", exc)
                _LOG.exception("automatic page label unavailable")
        finally:
            self._finish(pending, outcome, persisted=persisted)
            with self._dispatch:
                self._active -= 1
                self._dispatch.notify_all()

    def _finish(self, pending: _Pending, outcome: str, *, persisted: bool) -> None:
        with self._lock:
            self._counts[f"outcome_{outcome}"] += 1
            if pending.arm is LabelArm.WARM and not persisted:
                # Warm-up counts labels, so an unlabeled page returns its slot.
                self._warm_selected -= 1
                self._flush()
        self._log(pending, outcome)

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

    def _log(self, pending: _Pending, outcome: str) -> None:
        prediction = pending.prediction
        try:
            self.learning.append_log("label-decisions.jsonl", {
                "url_id": pending.url_id, "capture_id": pending.capture_id, "arm": pending.arm.name.lower(),
                "propensity": pending.propensity, "value": prediction.value, "epistemic": prediction.epistemic,
                "information": prediction.information, "percentile": prediction.percentile, "outcome": outcome,
            })
        except Exception:
            _LOG.exception("label decision log failed")

    def _failed(self, kind: str, exc: Exception) -> None:
        with self._lock:
            self._counts[f"{kind}_failures"] += 1
            self._last_error = f"{kind}: {type(exc).__name__}"

    def _flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic_replace_bytes(self.path, json.dumps({"warm_selected": self._warm_selected}).encode("utf-8"))

    def status_snapshot(self) -> dict[str, object]:
        with self._dispatch:
            active = self._active
        with self._lock:
            return {
                "state": "stopped" if self._stopping else "ready",
                "rate": self.policy.rate,
                "warm_selected": self._warm_selected,
                "warm_labels": self.policy.warm_labels,
                "counts": dict(self._counts),
                "last_error": self._last_error,
                "pending_labels": self._queue.qsize(),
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
        # The application cancels the provider after request_stop, before joining us.
        self._thread.join()


__all__ = ["LabelSampler"]
