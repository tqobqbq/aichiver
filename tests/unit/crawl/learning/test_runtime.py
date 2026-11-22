from __future__ import annotations

import json
import math
from threading import Event, Thread
import time
from unittest.mock import MagicMock

import numpy as np
import pytest

from site_package_sdk import LearningPrediction

from aichiver.crawl.learning.runtime import (
    CoordinatorLearningRuntime,
    build_coordinator_learning_runtime,
    profile_queries,
)
from aichiver.learning.page_model import ModelParameters, PageModel
from aichiver.learning.policy import load_topic_learning_policy
from tests.helpers.crawl import extract_page_features
from aichiver.learning.topic.profile import TopicProfile, TopicSeedUrl

POLICY = load_topic_learning_policy()
PARAMETERS = ModelParameters(
    prior_intercept=-2.0, intercept_variance=4.0, weight_variance_total=4.0,
    standardize_pages=3, percentile_window=100,
)
PAGE = extract_page_features(
    "<main><p>Rosarium notes describe the characters and their school in readable detail.</p></main>"
)


class _Encoder:
    dimension = 4

    def raw_features(self, text: str, keyword_score: float) -> np.ndarray:
        seed = sum(map(ord, text)) % 997
        vector = np.random.default_rng(seed).normal(size=self.dimension + 1)
        return np.append(vector, 3.0 * math.log1p(keyword_score))


def _runtime(tmp_path, *, every: int = 2, model: PageModel | None = None, **kwargs) -> CoordinatorLearningRuntime:
    return CoordinatorLearningRuntime(
        policy=POLICY, encoder=_Encoder(), model=PageModel(6, PARAMETERS) if model is None else model,
        checkpoint_path=tmp_path / "page-model.npz", checkpoint_every_updates=every, **kwargs,
    )


def test_disabled_runtime_is_unavailable_and_names_its_failure(tmp_path) -> None:
    failure = ValueError("policy is invalid")
    runtime = CoordinatorLearningRuntime(
        policy=None, encoder=None, model=None, checkpoint_path=tmp_path / "page-model.npz",
        checkpoint_every_updates=1, failure=failure,
    )
    assert runtime.predict_page(PAGE, observe=True) == LearningPrediction.unavailable()
    runtime.record_page_label(PAGE, "strong")
    assert runtime.status_lineage().frontier is None
    status = runtime.status_snapshot()
    assert (status["state"], status["error_kind"], status["model"]) == ("disabled", "ValueError", None)
    runtime.close()
    assert not (tmp_path / "page-model.npz").exists()


def test_prediction_serves_percentiles_only_after_the_scale_freezes(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    assert runtime.status_lineage().frontier == POLICY.frontier
    assert runtime.predict_page(extract_page_features("<p>Too short.</p>"), observe=True) == (
        LearningPrediction.unavailable()
    )
    cold = runtime.predict_page(PAGE, observe=True)
    assert cold.available and cold.percentile is None and cold.epistemic == pytest.approx(2.0)
    for _ in range(PARAMETERS.standardize_pages):
        warm = runtime.predict_page(PAGE, observe=True)
    assert warm.percentile is not None
    assert warm.verify is (warm.value >= 0.5)
    assert runtime.status_snapshot()["model"]["pages"] == PARAMETERS.standardize_pages


def test_reads_do_not_observe_pages(tmp_path) -> None:
    runtime = _runtime(tmp_path)
    runtime.predict_page(PAGE)
    assert runtime.status_snapshot()["model"]["pages"] == 0


def test_labels_checkpoint_on_schedule_and_close_saves_the_rest(tmp_path) -> None:
    lexicon = MagicMock()
    runtime = _runtime(tmp_path, every=2, lexicon=lexicon)
    path = tmp_path / "page-model.npz"
    runtime.record_page_label(PAGE, "weak")
    assert not path.exists()
    runtime.record_page_label(PAGE, "irrelevant")
    assert path.exists()
    runtime.record_page_label(PAGE, "strong")
    runtime.close()
    restored = PageModel.load(path, 6, PARAMETERS)
    assert restored.labels == 3
    assert restored.pending_targets == [1.0, 0.0, 1.0]  # weak counts as relevant
    assert lexicon.observe.call_count == 3
    lexicon.flush.assert_called_once_with()
    with pytest.raises(RuntimeError, match="closed"):
        runtime.record_page_label(PAGE, "strong")


def test_checkpoint_failure_degrades_status_without_losing_the_update(tmp_path) -> None:
    model = PageModel(6, PARAMETERS)
    model.save = MagicMock(side_effect=OSError("disk full"))
    runtime = _runtime(tmp_path, every=1, model=model)
    runtime.record_page_label(PAGE, "strong")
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
    runtime.record_frontier_decisions({"source_url_id": 1, "counts": {"percentile": 2, "tier_t1": 2}})
    runtime.record_frontier_decisions({"source_url_id": 2, "counts": {"pruned": 3}})
    assert runtime.frontier_decision_counts() == {"percentile": 2, "tier_t1": 2, "pruned": 3}
    lines = (tmp_path / "frontier-decisions.jsonl").read_text().splitlines()
    assert [json.loads(line)["source_url_id"] for line in lines] == [1, 2]
    assert runtime.status_snapshot()["frontier_decisions"]["pruned"] == 3


def _profile() -> TopicProfile:
    return TopicProfile(
        canonical_name="Rosarium", aliases=("Rosa",), transliterations=("ロサリウム",), negative_terms=("shop",),
        seed_urls=(TopicSeedUrl(url="https://example.com/"),), approved_terms=("Rosa", "Lillian"),
    )


def test_profile_queries_join_positive_terms_once() -> None:
    assert profile_queries(_profile()) == ("Rosarium", "Rosarium Rosa ロサリウム Lillian")


@pytest.mark.parametrize("missing", ["profile", "encoder"])
def test_builder_disables_learning_without_profile_or_encoder(tmp_path, missing) -> None:
    runtime = build_coordinator_learning_runtime(
        checkpoint_dir=tmp_path, checkpoint_every_updates=1, encoder_dir=tmp_path / "absent",
        profile=None if missing == "profile" else _profile(),
    )
    assert not runtime.enabled
    assert runtime.policy == POLICY
    assert type(runtime.failure).__name__ == ("PolicyError" if missing == "profile" else "FileNotFoundError")
