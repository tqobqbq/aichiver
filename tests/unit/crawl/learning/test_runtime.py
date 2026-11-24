from __future__ import annotations

import json
import math
from threading import Event, Thread
import time
from unittest.mock import MagicMock

import numpy as np
import pytest

from site_package_sdk import LearningPrediction

from aichiver.crawl.learning.runtime import CoordinatorLearningRuntime, build_coordinator_learning_runtime
from aichiver.db.enums import LabelArm
from aichiver.learning.page_model import ModelParameters, PageModel
from aichiver.learning.policy import load_topic_learning_policy
from aichiver.learning.reference import ReferenceSample
from tests.helpers.crawl import extract_page_features

POLICY = load_topic_learning_policy()
PARAMETERS = ModelParameters(
    prior_intercept=-2.0, prior_keyword_weight=1.0, intercept_variance=4.0, weight_variance_total=4.0,
)
ARMS = tuple(arm.name.lower() for arm in LabelArm)
REFERENCE = np.random.default_rng(0).normal(size=(50, 5))
PAGE = extract_page_features(
    "<main><p>Rosarium notes describe the characters and their school in readable detail.</p></main>"
)


class _Encoder:
    dimension = 5

    def raw_features(self, text: str, keyword_score: float) -> np.ndarray:
        seed = sum(map(ord, text)) % 997
        vector = np.random.default_rng(seed).normal(size=self.dimension)
        return np.append(vector, 3.0 * math.log1p(keyword_score))


def _model() -> PageModel:
    return PageModel(REFERENCE, PARAMETERS, ARMS)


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
    assert runtime.predict_page(PAGE) == first
    assert runtime.status_snapshot()["model"]["reference_pages"] == len(REFERENCE)


def test_labels_checkpoint_on_schedule_and_close_saves_the_rest(tmp_path) -> None:
    keyword_matcher = MagicMock()
    runtime = _runtime(tmp_path, every=2, keyword_matcher=keyword_matcher)
    path = tmp_path / "page-model.npz"
    runtime.record_page_label(PAGE, "weak", LabelArm.VALUE)
    assert not path.exists()
    runtime.record_page_label(PAGE, "irrelevant", LabelArm.RANDOM)
    assert path.exists()
    runtime.record_page_label(PAGE, "strong", LabelArm.MANUAL)
    runtime.close()
    restored = PageModel.load(path, REFERENCE, PARAMETERS, ARMS)
    assert restored.labels == 3
    arms = restored.status()["census"][0]["arms"]
    assert {arm: row["positives"] for arm, row in arms.items()} == {"value": 1, "random": 0, "manual": 1}  # weak is relevant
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


@pytest.mark.parametrize("missing", ["reference", "encoder", "dimension"])
def test_builder_disables_learning_without_reference_or_matching_encoder(tmp_path, monkeypatch, missing) -> None:
    if missing == "dimension":
        monkeypatch.setattr("aichiver.crawl.learning.runtime.PageEncoder", lambda path: _Encoder())
    runtime = build_coordinator_learning_runtime(
        checkpoint_dir=tmp_path, checkpoint_every_updates=1, encoder_dir=tmp_path / "absent",
        reference=None if missing == "reference" else ReferenceSample(REFERENCE[:, :4], ("page",) * len(REFERENCE)),
    )
    assert not runtime.enabled
    assert runtime.policy == POLICY
    assert type(runtime.failure).__name__ == ("FileNotFoundError" if missing == "encoder" else "PolicyError")
