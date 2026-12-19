from __future__ import annotations

import json
import time
from dataclasses import replace
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
import pytest

from aichiver.crawl.learning.runtime import (
    CoordinatorLearningRuntime,
    build_coordinator_learning_runtime,
)
from aichiver.db.enums import LabelArm
from aichiver.learning.page_model import ModelParameters, PageModel
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.learning.reference import ReferenceSample
from site_package_sdk import LearningPrediction
from tests.helpers.crawl import extract_page_features

POLICY = load_topic_learning_policy()
PARAMETERS = ModelParameters(
    prior_intercept=-2.0, prior_keyword_weight=1.0, intercept_variance=4.0, weight_variance_total=4.0,
)
ARMS = tuple(arm.name.lower() for arm in LabelArm)
REFERENCE = ReferenceSample(
    np.random.default_rng(0).normal(size=(50, 5)).astype(np.float32),
    ("ordinary reference page text",) * 50,
)
PAGE = extract_page_features(
    "<main><p>Rosarium notes describe the characters and their school in readable detail.</p></main>"
)


class _Encoder:
    dimension = 5
    fingerprint = "test"

    def encode(self, text: str) -> np.ndarray:
        seed = sum(map(ord, text)) % 997
        vec = np.random.default_rng(seed).normal(size=self.dimension)
        return vec / np.linalg.norm(vec)


def _model(*, reference: ReferenceSample | None = REFERENCE) -> PageModel:
    return PageModel(_Encoder.dimension, PARAMETERS, ARMS, reference=reference)


def _runtime(tmp_path, *, every: int = 2, model: PageModel | None = None, **kwargs) -> CoordinatorLearningRuntime:
    return CoordinatorLearningRuntime(
        policy=POLICY, encoder=_Encoder(), model=_model() if model is None else model,
        checkpoint_path=tmp_path / "page-model.npz", checkpoint_every_updates=every, **kwargs,
    )


def test_disabled_runtime_is_unavailable_and_names_its_failure(tmp_path) -> None:
    failure = ValueError("policy is invalid")
    runtime = CoordinatorLearningRuntime(
        policy=None, encoder=None, model=None, checkpoint_path=tmp_path / "page-model.npz",
        checkpoint_every_updates=1, failure=failure,
    )
    assert runtime.predict_page(PAGE) == LearningPrediction.unavailable()
    runtime.record_page_label(PAGE, "strong", LabelArm.MANUAL)
    assert runtime.status_lineage().frontier is None
    status = runtime.status_snapshot()
    assert (status["state"], status["error_kind"], status["model"]) == ("disabled", "ValueError", None)
    runtime.close()
    assert not (tmp_path / "page-model.npz").exists()


def test_prediction_ranks_a_page_from_the_first_one(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    assert runtime.status_lineage().frontier == POLICY.frontier
    assert runtime.predict_page(extract_page_features("<p>Too short.</p>")) == LearningPrediction.unavailable()
    first = runtime.predict_page(PAGE)
    assert first.available and 0.0 <= first.percentile <= 1.0
    assert first.verify is (first.value >= 0.5)
    assert first.acquisition > 0.0
    assert runtime.predict_page(PAGE) == first
    assert runtime.status_snapshot()["model"]["reference_pages"] == len(REFERENCE.texts)


def test_labels_checkpoint_on_schedule_and_close_saves_the_rest(tmp_path) -> None:
    keyword_matcher = MagicMock()
    keyword_matcher.base_snapshot.return_value = None
    runtime = _runtime(tmp_path, every=2, keyword_matcher=keyword_matcher)
    path = tmp_path / "page-model.npz"
    runtime.record_page_label(PAGE, "weak", LabelArm.VALUE, propensity=1.0, apex_key=1)
    assert not path.exists()
    runtime.record_page_label(PAGE, "irrelevant", LabelArm.RANDOM, propensity=0.05, apex_key=2)
    assert path.exists()
    runtime.record_page_label(PAGE, "strong", LabelArm.MANUAL, propensity=1.0, apex_key=3)
    assert runtime.convergence_metrics()[0] == 3
    runtime.close()
    restored = PageModel.load(path, _Encoder.dimension, PARAMETERS, ARMS, reference=REFERENCE)
    assert restored.labels == 3
    arms = restored.status()["census"][0]["arms"]
    assert {arm: row["positives"] for arm, row in arms.items()} == {"value": 1, "random": 0, "manual": 1}
    keyword_matcher.flush.assert_called_once_with()
    with pytest.raises(RuntimeError, match="closed"):
        runtime.record_page_label(PAGE, "strong", LabelArm.MANUAL)


def test_checkpoint_failure_degrades_status_without_losing_the_update(tmp_path) -> None:
    model = _model()
    model.save = MagicMock(side_effect=OSError("disk full"))
    runtime = _runtime(tmp_path, every=1, model=model)
    runtime.record_page_label(PAGE, "strong", LabelArm.WARM)
    assert model.labels == 1
    assert runtime.status_snapshot()["error_kind"] == "OSError"


def test_prediction_deadline_gives_up_while_the_model_is_busy(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    held, release = Event(), Event()

    def hold():
        with runtime._lock:
            held.set()
            release.wait(5)

    thread = Thread(target=hold)
    thread.start()
    try:
        assert held.wait(5)
        assert not runtime.predict_page(PAGE, deadline=time.monotonic() + 0.05).available
    finally:
        release.set()
        thread.join()
    assert runtime.predict_page(PAGE, deadline=time.monotonic() + 5).available


def test_observed_pages_reach_the_sampler_until_close(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    offered = []
    runtime.bind_page_observer(lambda *args: offered.append(args), status=lambda: {"state": "ready"})
    prediction = LearningPrediction(0.2)
    runtime.observe_page(7, 70, PAGE, prediction)
    assert runtime.status_snapshot()["sampling"] == {"state": "ready"}
    runtime.close()
    runtime.observe_page(8, 80, PAGE, prediction)
    assert offered == [(7, 70, PAGE, prediction)]
    assert runtime.status_snapshot()["state"] == "stopped"


def test_frontier_decisions_are_counted_and_logged(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    runtime.record_frontier_decisions({"source_url_id": 1, "counts": {"percentile": 2, "hop": 2}})
    runtime.record_frontier_decisions({"source_url_id": 2, "counts": {"pruned": 3}})
    assert runtime.frontier_decision_counts() == {"percentile": 2, "hop": 2, "pruned": 3}
    lines = (tmp_path / "frontier-decisions.jsonl").read_text().splitlines()
    assert [json.loads(line)["source_url_id"] for line in lines] == [1, 2]
    assert runtime.status_snapshot()["frontier_decisions"]["pruned"] == 3


def test_builder_enables_online_reservoir_when_reference_omitted(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("aichiver.crawl.learning.runtime.PageEncoder", lambda _path: _Encoder())
    runtime = build_coordinator_learning_runtime(
        checkpoint_dir=tmp_path, checkpoint_every_updates=1, encoder_dir=tmp_path / "encoder",
        reference=None,
    )
    assert runtime.enabled
    assert runtime.status_snapshot()["model"]["reference_mode"] == "online_reservoir"
    runtime.observe_unlabeled(PAGE, apex_key=1)
    assert runtime._model._res_seen == 1


def test_observe_unlabeled_skips_keyword_background_for_topic_positive_pages(tmp_path) -> None:
    seen: list[tuple[str, int | None]] = []

    class _Matcher:
        def observe_background(self, text: str, *, apex_key: int | None = None) -> None:
            seen.append((text, apex_key))

        def snapshot(self):
            return SimpleNamespace(confirmed_dictionary=())

        def status_snapshot(self):
            return {}

    runtime = _runtime(tmp_path)
    runtime._keyword_matcher = _Matcher()
    # High-confidence predicted positive page is excluded from keyword contrast background
    runtime.observe_unlabeled(PAGE, apex_key=1, prediction=LearningPrediction(0.25, 0.99))
    assert seen == []
    # Page matching a primary topic term is excluded even without a high prediction
    primary_page = replace(PAGE, primary_distinct=1, primary_occurrences=1)
    runtime.observe_unlabeled(primary_page, apex_key=2, prediction=LearningPrediction(0.01, 0.5))
    assert seen == []
    # Ordinary low-value page without primary terms enters background normally
    runtime.observe_unlabeled(PAGE, apex_key=3, prediction=LearningPrediction(0.005, 0.3))
    assert seen == [(PAGE.readable_text, 3)]


@pytest.mark.parametrize("missing", ["encoder", "dimension"])
def test_builder_disables_learning_without_matching_encoder(tmp_path, monkeypatch, missing) -> None:
    if missing == "dimension":
        monkeypatch.setattr("aichiver.crawl.learning.runtime.PageEncoder", lambda _path: _Encoder())
    runtime = build_coordinator_learning_runtime(
        checkpoint_dir=tmp_path, checkpoint_every_updates=1, encoder_dir=tmp_path / "absent",
        reference=ReferenceSample(REFERENCE.embeddings[:, :4], REFERENCE.texts),
    )
    assert not runtime.enabled
    assert runtime.policy == POLICY
    assert type(runtime.failure).__name__ == ("FileNotFoundError" if missing == "encoder" else "PolicyError")


def test_direct_drives_verification_and_acquisition_while_strength_and_discovery_are_review_only() -> None:
    from aichiver.crawl.learning.runtime import prediction_from_score
    from aichiver.learning.page_model import PageScore

    score = PageScore(0.49, 0.995, fisher_info=0.15, disagreement=0.35, strong=0.2, discovery=0.99)
    pred = prediction_from_score(score)
    assert pred.value == 0.49 and pred.verify is False
    assert pred.acquisition == pytest.approx(0.40 * 0.15 + 0.35 * 0.35 + 0.25 * 0.7)
    assert pred.weak == pytest.approx(0.29)
    assert pred.expected_value == pytest.approx(0.316)
    assert prediction_from_score(replace(score, discovery=0, strong=0.01)).acquisition == pred.acquisition
    assert prediction_from_score(replace(score, p=0.5, discovery=0)).verify is True


def test_discovery_only_feedback_survives_restart_without_a_direct_vote(tmp_path) -> None:
    runtime = _runtime(tmp_path, every=1)
    before = runtime.predict_page(PAGE)
    runtime.record_page_label(PAGE, "abstain", LabelArm.MANUAL, discovery="unknown")
    assert not runtime.checkpoint_path.exists()
    runtime.record_page_label(PAGE, "abstain", LabelArm.MANUAL, discovery="useful", capture_id=3)
    assert runtime.convergence_metrics()[0] == 0
    restored = PageModel.load(runtime.checkpoint_path, _Encoder.dimension, PARAMETERS, ARMS, reference=REFERENCE)
    prediction = _runtime(tmp_path, model=restored).predict_page(PAGE)
    assert prediction.discovery > before.discovery
    assert prediction.value == before.value
    assert prediction.acquisition == before.acquisition
    assert prediction.percentile == before.percentile
    assert restored.status()["target_counts"] == {"direct": 0, "strong_given_direct": 0, "discovery": 1}
