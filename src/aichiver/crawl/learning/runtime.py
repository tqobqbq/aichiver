"""Coordinator-owned page model, prediction RPC, comparison logs and checkpoint.

This is the only production composition allowed to own mutable model state.
Resident package Cells read predictions; the host feeds committed fetched pages
and labels after their package transaction COMMIT.
"""

from __future__ import annotations

import json
import logging
import math
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from threading import Lock, RLock

from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.db.enums import LabelArm
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.page_model import (
    ModelParameters,
    PageEncoder,
    PageModel,
    PageScore,
    fast_sparse_hash,
)
from aichiver.learning.page_targets import PageTargets
from aichiver.learning.policy import (
    PolicyError,
    TopicLearningPolicy,
    load_topic_learning_policy,
)
from aichiver.learning.reference import ReferenceSample
from aichiver.learning.topic.features import PageFeatureExtraction
from aichiver.learning.topic.sections import section_features
from site_package_sdk import LearningLineageSnapshot, LearningPrediction

_LOG = logging.getLogger(__name__)
CHECKPOINT_NAME = "page-model-v5.npz"
PRETRAINED_MODEL = Path(__file__).resolve().parents[4] / "config" / "topic-page-model.npz"
VERIFY_VALUE = 0.5


def prediction_from_score(score: PageScore) -> LearningPrediction:
    acquisition = 0.40 * score.fisher_info + 0.35 * score.disagreement + 0.25 * math.sqrt(score.p)
    return LearningPrediction(
        score.p, score.percentile, verify=score.p >= VERIFY_VALUE,
        acquisition=acquisition, disagreement=score.disagreement,
        strong=score.strong, discovery=score.discovery,
    )


def encode_page(encoder: PageEncoder, extraction: PageFeatureExtraction, base: KeywordMatcherSnapshot | None):
    """Keep lexical and section coordinates fixed while scalar evidence follows the live vocabulary."""
    return (
        encoder.encode(extraction.readable_text),
        extraction.scalar_features(),
        section_features(extraction.label_text or extraction.readable_text, base),
        fast_sparse_hash(extraction.readable_text, confirmed_terms=() if base is None else base.confirmed_dictionary),
    )


class CoordinatorLearningRuntime:
    """Serialized owner of the page model. Encoding runs outside its lock.

    Without a valid policy or encoder, predictions are unavailable, every link is
    admitted as before learning existed, and status names the failure. A bootstrap
    reference sample is optional; when omitted the model self-bootstraps from its
    online reservoir of committed pages.
    """

    def __init__(
        self, *, policy: TopicLearningPolicy | None, encoder: PageEncoder | None, model: PageModel | None,
        checkpoint_path: Path, checkpoint_every_updates: int,
        keyword_matcher: TopicKeywordMatcherRuntime | None = None, failure: BaseException | None = None,
    ) -> None:
        self.policy = policy
        self._encoder = encoder
        self._model = model
        self._checkpoint_path = checkpoint_path
        self._checkpoint_every_updates = checkpoint_every_updates
        self._keyword_matcher = keyword_matcher
        self._failure = failure
        self._lock = RLock()
        self._log_lock = Lock()
        self._unsaved_updates = 0
        self._reference_dirty = False
        self._observer: Callable[[int, int, PageFeatureExtraction, LearningPrediction], None] | None = None
        self._sampler_status: Callable[[], dict[str, object]] | None = None
        self._frontier_counts: Counter[str] = Counter()
        self._closed = False

    @property
    def enabled(self) -> bool:
        return self._model is not None

    @property
    def failure(self) -> BaseException | None:
        return self._failure

    @property
    def checkpoint_path(self) -> Path:
        return self._checkpoint_path

    @property
    def pretrained_path(self) -> Path | None:
        return None if self._model is None else self._model.pretrained_path

    def _encode_inputs(self, extraction: PageFeatureExtraction):
        base = None if self._keyword_matcher is None else self._keyword_matcher.base_snapshot()
        return encode_page(self._encoder, extraction, base)

    def predict_page(self, extraction: PageFeatureExtraction, *, deadline: float | None = None) -> LearningPrediction:
        if self._model is None or not extraction.has_sufficient_label_evidence:
            return LearningPrediction.unavailable()
        emb, scalars, sections, sp_vec = self._encode_inputs(extraction)
        if not _acquire_before(self._lock, deadline):
            return LearningPrediction.unavailable()
        try:
            self._require_open()
            score = self._model.score(emb, scalars, sections=sections, sparse_vec=sp_vec)
        finally:
            self._lock.release()
        return prediction_from_score(score)

    def observe_unlabeled(
        self,
        extraction: PageFeatureExtraction,
        *,
        apex_key: int | None = None,
        prediction: LearningPrediction | None = None,
    ) -> None:
        """Feed a committed fetched page into the online reference and keyword background pools."""
        if self._closed or not extraction.has_sufficient_label_evidence:
            return
        likely_topic_positive = (
            extraction.primary_distinct > 0
            or (prediction is not None and prediction.available and (prediction.value or 0.0) >= 0.10)
        )
        if self._keyword_matcher is not None and not likely_topic_positive:
            self._keyword_matcher.observe_background(extraction.readable_text, apex_key=apex_key)
        if self._model is None or self._model.reference_mode != "online_reservoir":
            return
        emb, scalars, sections, sp_vec = self._encode_inputs(extraction)
        with self._lock:
            if not self._closed:
                self._model.observe_unlabeled(emb, sp_vec, scalars=scalars, sections=sections)
                self._reference_dirty = True

    def record_page_label(
        self,
        extraction: PageFeatureExtraction,
        label: str,
        arm: LabelArm,
        *,
        discovery: str = "unknown",
        capture_id: int | None = None,
        propensity: float = 1.0,
        apex_key: int | None = None,
    ) -> None:
        """Learn each known outcome after COMMIT, including discovery-only feedback."""
        if self._model is None or not extraction.has_sufficient_label_evidence:
            return
        targets = PageTargets.from_labels(label, discovery)
        if targets.direct is None and targets.discovery is None:
            return
        emb, scalars, sections, sp_vec = self._encode_inputs(extraction)
        with self._lock:
            self._require_open()
            self._model.update(
                emb,
                scalars,
                targets,
                arm.name.lower(),
                sections=sections,
                sparse_vec=sp_vec,
                propensity=propensity,
                apex_key=apex_key,
                capture_id=capture_id,
            )
            self._unsaved_updates += 1
            if self._unsaved_updates >= self._checkpoint_every_updates:
                self._save()

    def convergence_metrics(self) -> tuple[int, float]:
        """Return ``(labels, last_delta_w)`` for adaptive label-rate scheduling."""
        with self._lock:
            if self._model is None:
                return 0, 1.0
            return self._model.labels, self._model.last_delta_w

    def status_lineage(self, *, deadline: float | None = None) -> LearningLineageSnapshot:
        return LearningLineageSnapshot(
            frontier=None if self._model is None else self.policy.frontier,
            keyword_matcher=None if self._keyword_matcher is None else self._keyword_matcher.snapshot(),
        )

    def bind_page_observer(
        self, observer: Callable[[int, int, PageFeatureExtraction, LearningPrediction], None],
        *, status: Callable[[], dict[str, object]],
    ) -> None:
        self._observer = observer
        self._sampler_status = status

    def observe_page(
        self, url_id: int, capture_id: int, extraction: PageFeatureExtraction, prediction: LearningPrediction,
    ) -> None:
        """A fetched page's transaction committed; update unlabeled pools and offer it for labeling."""
        if self._closed:
            return
        observer = self._observer
        if observer is not None:
            observer(url_id, capture_id, extraction, prediction)
        else:
            self.observe_unlabeled(extraction, prediction=prediction)

    def record_frontier_decisions(self, entry: dict[str, object]) -> None:
        """Count one source page's admission decisions and append them to the comparison log."""
        with self._log_lock:
            self._frontier_counts.update(entry["counts"])
        self.append_log("frontier-decisions.jsonl", entry)

    def frontier_decision_counts(self) -> dict[str, int]:
        """Discovery decisions by reason and admitted tier since this process started."""
        with self._log_lock:
            return dict(self._frontier_counts)

    def append_log(self, name: str, entry: dict[str, object]) -> None:
        line = json.dumps({"at": round(time.time(), 3), **entry}, separators=(",", ":"), allow_nan=False)
        path = self._checkpoint_path.parent / name
        with self._log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def status_snapshot(self) -> dict[str, object]:
        with self._lock:
            failure = self._failure
            status = {
                "state": "stopped" if self._closed else "disabled" if self._model is None else "ready",
                "policy_version": None if self.policy is None else self.policy.version,
                "error_kind": None if failure is None else type(failure).__name__,
                "error": None if failure is None else str(failure)[:500],
                "model": None if self._model is None else self._model.status(),
            }
        sampler = self._sampler_status
        status["sampling"] = None if sampler is None else sampler()
        status["frontier_decisions"] = self.frontier_decision_counts()
        status["keyword_matcher"] = None if self._keyword_matcher is None else self._keyword_matcher.status_snapshot()
        return status

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._unsaved_updates or self._reference_dirty:
                self._save()
            if self._keyword_matcher is not None:
                self._keyword_matcher.flush()

    def _save(self) -> None:
        try:
            self._model.save(self._checkpoint_path)
        except Exception as failure:  # noqa: BLE001 - a checkpoint failure cannot invalidate a committed label
            # Labels follow a known COMMIT; a failed checkpoint only degrades learning.
            _LOG.exception("page model checkpoint failed")
            self._failure = failure
        else:
            self._unsaved_updates = 0
            self._reference_dirty = False

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("coordinator learning runtime is closed")


def build_coordinator_learning_runtime(
    *, checkpoint_dir: str | Path, checkpoint_every_updates: int, encoder_dir: str | Path,
    reference: ReferenceSample | None = None, policy_path: str | Path | None = None,
    keyword_matcher: TopicKeywordMatcherRuntime | None = None,
    pretrained: Path | None = PRETRAINED_MODEL,
) -> CoordinatorLearningRuntime:
    """Restore the page model; missing policy or encoder disables learning, reference is optional."""
    checkpoint_path = Path(checkpoint_dir) / CHECKPOINT_NAME
    policy = encoder = model = failure = None
    try:
        policy = load_topic_learning_policy(policy_path)
        encoder = PageEncoder(Path(encoder_dir))
        if reference is not None and reference.embeddings.shape[1] != encoder.dimension:
            raise PolicyError("reference sample was built with another encoder")
        parameters = ModelParameters(**asdict(policy.model))
        model = PageModel.load(
            checkpoint_path,
            encoder.dimension,
            parameters,
            tuple(arm.name.lower() for arm in LabelArm),
            reference=reference,
            reference_vocabulary=None if keyword_matcher is None else keyword_matcher.base_snapshot(),
            encoder_fingerprint=encoder.fingerprint,
            pretrained=pretrained if keyword_matcher is not None else None,
        )
        model.prepare_reference()
    except Exception as exc:  # noqa: BLE001 - encoder and checkpoint failures must leave crawling available
        _LOG.exception("topic learning is disabled")
        encoder = model = None
        failure = exc
    return CoordinatorLearningRuntime(
        policy=policy, encoder=encoder, model=model, checkpoint_path=checkpoint_path,
        checkpoint_every_updates=checkpoint_every_updates, keyword_matcher=keyword_matcher, failure=failure,
    )


def _acquire_before(lock: RLock, deadline: float | None) -> bool:
    if deadline is None:
        return lock.acquire()
    remaining = deadline - time.monotonic()
    return remaining > 0.0 and lock.acquire(timeout=remaining)


__all__ = ["CoordinatorLearningRuntime", "build_coordinator_learning_runtime"]
