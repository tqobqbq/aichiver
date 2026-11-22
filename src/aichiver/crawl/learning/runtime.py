"""Coordinator-owned page model, prediction RPC, comparison logs and checkpoint.

This is the only production composition allowed to own mutable model state.
Resident package Cells read predictions; the host feeds fetched pages and
labels after their package transaction COMMIT.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import json
import logging
from pathlib import Path
from threading import Lock, RLock
import time

from site_package_sdk import LearningLineageSnapshot, LearningPrediction

from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.crawl.learning.label_authority import page_label_probabilities
from aichiver.learning.page_model import ModelParameters, PageEncoder, PageModel
from aichiver.learning.policy import PolicyError, TopicLearningPolicy, load_topic_learning_policy
from aichiver.learning.topic.features import PageFeatureExtraction
from aichiver.learning.topic.profile import TopicProfile

_LOG = logging.getLogger(__name__)
CHECKPOINT_NAME = "page-model.npz"
VERIFY_VALUE = 0.5


class CoordinatorLearningRuntime:
    """Serialized owner of the page model; encoding runs outside its lock.

    Without a valid policy or encoder, predictions are unavailable, every link
    is admitted as before learning existed, and status names the failure.
    """

    def __init__(
        self, *, policy: TopicLearningPolicy | None, encoder: PageEncoder | None, model: PageModel | None,
        checkpoint_path: Path, checkpoint_every_updates: int,
        lexicon: TopicKeywordMatcherRuntime | None = None, failure: BaseException | None = None,
    ) -> None:
        self.policy = policy
        self._encoder = encoder
        self._model = model
        self._checkpoint_path = checkpoint_path
        self._checkpoint_every_updates = checkpoint_every_updates
        self._lexicon = lexicon
        self._failure = failure
        self._lock = RLock()
        self._log_lock = Lock()
        self._unsaved_updates = 0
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

    def predict_page(
        self, extraction: PageFeatureExtraction, *, observe: bool = False, deadline: float | None = None,
    ) -> LearningPrediction:
        """Score one page; ``observe`` counts a fetched page toward scale and percentiles."""
        if self._model is None or not extraction.has_sufficient_label_evidence:
            return LearningPrediction.unavailable()
        raw = self._encoder.raw_features(extraction.readable_text, extraction.keyword_score)
        if not _acquire_before(self._lock, deadline):
            return LearningPrediction.unavailable()
        try:
            self._require_open()
            score = self._model.score(raw, observe=observe)
        finally:
            self._lock.release()
        return LearningPrediction(
            score.p, score.epistemic, score.mutual_information, score.percentile, verify=score.p >= VERIFY_VALUE,
        )

    def record_page_label(self, extraction: PageFeatureExtraction, label: str) -> None:
        """Consume one independent categorical label; strong and weak pages are both relevant."""
        if self._lexicon is not None:
            self._lexicon.observe(extraction.readable_text, page_label_probabilities(label), labeled=True)
        if self._model is None or not extraction.has_sufficient_label_evidence:
            return
        raw = self._encoder.raw_features(extraction.readable_text, extraction.keyword_score)
        with self._lock:
            self._require_open()
            self._model.update(raw, float(label != "irrelevant"))
            self._unsaved_updates += 1
            if self._unsaved_updates >= self._checkpoint_every_updates:
                self._save()

    def status_lineage(self, *, deadline: float | None = None) -> LearningLineageSnapshot:
        return LearningLineageSnapshot(
            frontier=None if self._model is None else self.policy.frontier,
            keyword_matcher=None if self._lexicon is None else self._lexicon.snapshot(),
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
        """A fetched page's transaction committed; offer it for labeling."""
        observer = self._observer
        if observer is not None and not self._closed:
            observer(url_id, capture_id, extraction, prediction)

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
        status["lexicon"] = None if self._lexicon is None else self._lexicon.status_snapshot()
        return status

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._unsaved_updates:
                self._save()
            if self._lexicon is not None:
                self._lexicon.flush()

    def _save(self) -> None:
        try:
            self._model.save(self._checkpoint_path)
        except Exception as failure:
            # Labels follow a known COMMIT; a failed checkpoint only degrades learning.
            _LOG.exception("page model checkpoint failed")
            self._failure = failure
        else:
            self._unsaved_updates = 0

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("coordinator learning runtime is closed")


def profile_queries(profile: TopicProfile) -> tuple[str, str]:
    """Zero-shot queries: the canonical name and every positive profile term."""
    terms = dict.fromkeys((profile.canonical_name, *profile.aliases, *profile.transliterations, *profile.approved_terms))
    return profile.canonical_name, " ".join(terms)


def build_coordinator_learning_runtime(
    *, checkpoint_dir: str | Path, checkpoint_every_updates: int, encoder_dir: str | Path,
    profile: TopicProfile | None, policy_path: str | Path | None = None,
    lexicon: TopicKeywordMatcherRuntime | None = None,
) -> CoordinatorLearningRuntime:
    """Restore the page model; a missing policy, profile or encoder disables learning."""
    checkpoint_path = Path(checkpoint_dir) / CHECKPOINT_NAME
    policy = encoder = model = failure = None
    try:
        policy = load_topic_learning_policy(policy_path)
        if profile is None:
            raise PolicyError("topic profile is unavailable")
        encoder = PageEncoder(Path(encoder_dir), profile_queries(profile))
        parameters = ModelParameters(**{
            name: getattr(policy.model, name) for name in ModelParameters.__dataclass_fields__
        })
        model = PageModel.load(checkpoint_path, encoder.dimension + 2, parameters)
    except Exception as exc:
        _LOG.exception("topic learning is disabled")
        encoder = model = None
        failure = exc
    return CoordinatorLearningRuntime(
        policy=policy, encoder=encoder, model=model, checkpoint_path=checkpoint_path,
        checkpoint_every_updates=checkpoint_every_updates, lexicon=lexicon, failure=failure,
    )


def _acquire_before(lock: RLock, deadline: float | None) -> bool:
    if deadline is None:
        return lock.acquire()
    remaining = deadline - time.monotonic()
    return remaining > 0.0 and lock.acquire(timeout=remaining)


__all__ = ["CoordinatorLearningRuntime", "build_coordinator_learning_runtime", "profile_queries"]
