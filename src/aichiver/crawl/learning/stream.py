"""Bounded, once-only fast-feedback learning and asynchronous priority labeling.

The queue holds only in-flight evidence. Neither documents nor feature vectors
are written to a learning dataset; checkpoints contain aggregate state only.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import math
from pathlib import Path
from queue import Empty, Full, PriorityQueue
from itertools import count
from threading import Condition, RLock, Thread

from site_package_sdk import FeatureVector, LearningPrediction
from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.infra.process.tree import AuthoringProcessCancelled

from aichiver.crawl.learning.label_authority import page_label_probabilities
from aichiver.archive.persistence import lock_get_url_state_and_latest_capture
from aichiver.crawl.learning.providers import PageLabelChoice, PageLabelProviderClosed, PageLabelRequest
from aichiver.db.enums import PageDiscoveryLabel, PageLabelSource
from aichiver.learning.topic.streaming_lexicon import LexiconPrediction
from aichiver.page_reward import PageRewardObservation, PageRewardSource

_LOG = logging.getLogger(__name__)
MAX_PENDING_LABELS = 32
MIN_LABEL_PRIORITY = 0.02
COLD_START_LABELS = 32.0


@dataclass(slots=True)
class AdaptiveLabelPriority:
    """Composite priority from uncertainty, trust, novelty, drift and cold start."""

    labels: int = 0
    fast_error: float = 0.0
    slow_error: float = 0.0

    def score(self, probabilities, *, trust: float, novelty: float = 0.0) -> float:
        entropy = -sum(p * math.log(p) for p in probabilities if p > 0) / math.log(3)
        cold = COLD_START_LABELS / (COLD_START_LABELS + self.labels)
        drift = min(1.0, max(0.0, self.fast_error - self.slow_error) * 5)
        return min(1.0, max(MIN_LABEL_PRIORITY, cold, 0.4 * entropy * (1.0 - trust), novelty, drift))

    def observe(self, prediction, target) -> None:
        error = sum((p - y) ** 2 for p, y in zip(prediction, target)) / 2
        self.labels += 1
        self.fast_error += 0.1 * (error - self.fast_error)
        self.slow_error += 0.01 * (error - self.slow_error)


@dataclass(frozen=True, slots=True)
class _PendingPage:
    ticket: object
    capture_id: int
    features: object
    prediction: LearningPrediction
    observation: PageRewardObservation | None


class FastFeedbackLearner:
    """Online branch assembled only when the learning policy enables updates."""

    def __init__(self, *, learning, matcher, review, sessions, provider, checkpoint_path: Path) -> None:
        self.learning = learning
        self.matcher = matcher
        self.review = review
        self.sessions = sessions
        self.provider = provider
        self.path = checkpoint_path
        self.priority = AdaptiveLabelPriority()
        if self.path.exists():
            self.priority = AdaptiveLabelPriority(**json.loads(self.path.read_text(encoding="utf-8")))
        self._queue = PriorityQueue(maxsize=MAX_PENDING_LABELS)
        self._sequence = count()
        self._lock = RLock()
        self._stopping = False
        self._closed = False
        self._events = 0
        self._label_failures = 0
        self._last_label_error: dict[str, str | None] | None = None
        self._label_degraded = False
        self._learning_failures = 0
        self._last_learning_error: dict[str, str] | None = None
        self._learning_degraded = False
        self._scheduling_failures = 0
        self._last_scheduling_error: dict[str, str] | None = None
        self._scheduling_degraded = False
        self._dispatch = Condition()
        self._workers: set[Thread] = set()
        self._active_labels = 0
        self._thread = Thread(target=self._run, name="fast-feedback-labels", daemon=True)
        self._thread.start()

    def observe_fast(self, ticket, observation, capture_id: int | None = None, features=None) -> None:
        if self._stopping or capture_id is None:
            return
        vocabulary = None if self.matcher is None else self.matcher.snapshot()
        with self.sessions() as db:
            if features is None:
                evidence = self.review.page_evidence(db, url_id=ticket.url_id, vocabulary=vocabulary)
                if evidence is None or evidence.capture_id != capture_id:
                    return
                features = evidence.features
            if not features.readable_text:
                return
            state, latest = lock_get_url_state_and_latest_capture(db, ticket.url_id)
            if latest != capture_id:
                return
            state.learning_capture_id = capture_id
            db.commit()
        prediction = self.learning.predict_page(FeatureVector(features.vector.indices))
        if prediction.class_probabilities is None:
            return
        event = _PendingPage(ticket, capture_id, features, prediction, observation)
        with self._lock:
            if self._stopping:
                return
            priority = self.priority.score(
                prediction.base_class_probabilities, trust=prediction.trust,
                novelty=max(
                    0.5 * self.learning.page_feature_novelty(FeatureVector(features.vector.indices)),
                    min(1.0, abs(sum(prediction.class_probabilities[:2]) - sum(prediction.base_class_probabilities[:2])) * 2),
                ),
            )
            if self.provider is not None and features.vector.has_sufficient_label_evidence:
                try:
                    self._queue.put_nowait((-priority, next(self._sequence), event))
                    return
                except Full:
                    pass
            # A full annotation queue loses only a label opportunity, not word learning.
            self._consume(event)

    def observe_label(self, url_id, features, decision) -> None:
        if self._stopping:
            return
        # Review has verified current Capture == the last fast-feedback Capture
        # under the URL-state lock before dispatching this post-COMMIT event.
        prediction = self.learning.predict_page(FeatureVector(features.vector.indices))
        if prediction.class_probabilities is None:
            return
        with self._lock:
            if not self._stopping:
                try:
                    self._learn(features, prediction, self._observation(decision))
                except Exception as exc:
                    self._record_learning_failure(exc)
                    raise

    def _run(self) -> None:
        try:
            self._dispatch_labels()
        finally:
            for worker in self._workers:
                worker.join()

    def _dispatch_labels(self) -> None:
        while True:
            with self._dispatch:
                self._workers = {worker for worker in self._workers if worker.is_alive()}
            if not self._stopping:
                try:
                    limit = getattr(self.provider, "concurrency_limit", lambda: 5)()
                except Exception as exc:
                    with self._lock:
                        log_failure = not self._scheduling_degraded
                        self._scheduling_degraded = True
                        self._scheduling_failures += 1
                        self._last_scheduling_error = {"kind": type(exc).__name__}
                    if log_failure:
                        _LOG.exception("fast-feedback label scheduling unavailable")
                    with self._dispatch:
                        if not self._stopping:
                            self._dispatch.wait(timeout=0.5)
                    continue
                with self._lock:
                    self._scheduling_degraded = False
                with self._dispatch:
                    if len(self._workers) >= limit:
                        self._dispatch.wait(timeout=0.1)
                        continue
            if self._stopping and self._queue.empty():
                return
            try:
                _priority, _sequence, event = self._queue.get(timeout=0.1)
            except Empty:
                continue
            if self._stopping:
                self._process(event, worker=False)
                continue
            worker = Thread(target=self._process, args=(event,), name="fast-feedback-label", daemon=True)
            with self._dispatch:
                self._workers.add(worker)
                self._active_labels += 1
            worker.start()

    def _process(self, event, *, worker=True) -> None:
        try:
            observation = None
            discovery = PageDiscoveryLabel.UNKNOWN
            if not self._stopping:
                try:
                    decision = self.provider.label(PageLabelRequest(
                        event.ticket.url_id, event.features, automatic=True, capture_id=event.capture_id,
                    ))
                    if not self._stopping and decision.should_persist:
                        with self.sessions() as db:
                            self.review.record_page_label(
                                db, url_id=event.ticket.url_id, decision=decision,
                                features=event.features, expected_capture_id=event.capture_id,
                                notify_learning=False,
                            )
                        observation = self._observation(decision)
                        discovery = decision.discovery
                except Exception as exc:
                    # Refusal, stale capture and provider failure never mean irrelevant.
                    with self._lock:
                        shutdown_cancel = self._stopping and isinstance(
                            exc, (AuthoringProcessCancelled, PageLabelProviderClosed),
                        )
                        if not shutdown_cancel:
                            self._label_failures += 1
                            self._label_degraded = True
                            metrics = getattr(exc.__cause__ or exc, "metrics", None)
                            self._last_label_error = {
                                "kind": type(exc).__name__,
                                "category": getattr(metrics, "failure_category", None),
                            }
                    if not shutdown_cancel:
                        _LOG.exception("fast-feedback label unavailable")
                else:
                    with self._lock:
                        self._label_degraded = False
            self._consume(event, observation, discovery=discovery)
        except Exception:
            _LOG.exception("fast-feedback learning failed")
        finally:
            self._queue.task_done()
            with self._dispatch:
                if worker:
                    self._active_labels -= 1
                self._dispatch.notify_all()

    def _consume(self, event, observation=None, *, discovery=PageDiscoveryLabel.UNKNOWN) -> None:
        # Only a newly obtained independent label updates the page learner and
        # annotation metrics. Reusing the current URL label is still valid for
        # this incoming link, but is not another independent page annotation.
        try:
            self._learn(event.features, event.prediction, observation)
            if discovery is not PageDiscoveryLabel.UNKNOWN:
                self.learning.record_link_discovery(event.ticket, discovery)
            observation = observation or event.observation or PageRewardObservation.from_page_prediction(event.prediction)
            if observation is not None:
                self.learning.finish_fast_observation(event.ticket, observation)
        except Exception as exc:
            self._record_learning_failure(exc)
            raise
        else:
            with self._lock:
                self._learning_degraded = False

    def _record_learning_failure(self, exc: Exception) -> None:
        # Partial learning may already be applied: expose the failure, never replay.
        with self._lock:
            self._learning_failures += 1
            self._last_learning_error = {"kind": type(exc).__name__}
            self._learning_degraded = True

    def _learn(self, features, prediction, observation) -> None:
        base = prediction.base_class_probabilities
        labeled = observation is not None and observation.authoritative
        probabilities = observation.class_probabilities if labeled else base
        weight = observation.trust if labeled else prediction.trust
        with self._lock:
            if labeled:
                self.learning.record_page_label(
                    FeatureVector(features.vector.indices), probabilities,
                    weight=weight, prediction=prediction,
                )
                self.priority.observe(base, probabilities)
            if self.matcher is not None:
                if labeled:
                    self.matcher.update_fusion(LexiconPrediction(
                        base, prediction.class_probabilities,
                        prediction.lexical_score, prediction.fusion_weight,
                    ), probabilities, weight=weight)
                self.matcher.observe(features.readable_text, probabilities, labeled=labeled, weight=weight)
            self._events += 1
            if self._events % 64 == 0:
                self._flush()

    @staticmethod
    def _observation(decision):
        if decision.label is PageLabelChoice.ABSTAIN:
            return None
        probabilities = page_label_probabilities(decision.label.value)
        return PageRewardObservation(
            value=sum(probabilities[:2]),
            trust=1.0 if decision.provenance.source is PageLabelSource.HUMAN else decision.confidence,
            source=PageRewardSource(decision.provenance.source.value),
            class_probabilities=probabilities,
        )

    def _flush(self) -> None:
        if self.matcher is not None:
            self.matcher.flush()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({
            "labels": self.priority.labels, "fast_error": self.priority.fast_error,
            "slow_error": self.priority.slow_error,
        }, allow_nan=False).encode("utf-8")
        atomic_replace_bytes(self.path, payload)

    def status_snapshot(self) -> dict[str, object]:
        with self._dispatch:
            active_labels = self._active_labels
        with self._lock:
            priority = self.priority
            return {
                "state": "stopped" if self._stopping else "degraded" if self._label_degraded or self._learning_degraded or self._scheduling_degraded else "ready",
                "scheduling_failures": self._scheduling_failures,
                "last_scheduling_error": self._last_scheduling_error,
                "label_failures": self._label_failures,
                "last_label_error": self._last_label_error,
                "learning_failures": self._learning_failures,
                "last_learning_error": self._last_learning_error,
                "independent_labels": priority.labels,
                "fast_error": priority.fast_error,
                "slow_error": priority.slow_error,
                "error_metric": "multiclass-brier-half",
                "minimum_label_priority": MIN_LABEL_PRIORITY,
                "cold_start_priority": COLD_START_LABELS / (COLD_START_LABELS + priority.labels),
                "pending_labels": self._queue.qsize(),
                "active_labels": active_labels,
                "pending_label_limit": MAX_PENDING_LABELS,
                "provider_available": self.provider is not None,
            }

    def request_stop(self) -> None:
        """Stop accepting evidence and queued label calls before provider cancellation."""
        with self._lock:
            self._stopping = True
        with self._dispatch:
            self._dispatch.notify_all()

    def close(self) -> None:
        self.request_stop()
        with self._lock:
            if self._closed:
                return
            self._closed = True
        # The application cancels the provider after request_stop, before joining us.
        self._thread.join()
        with self._lock:
            self._flush()
