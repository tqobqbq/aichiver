from __future__ import annotations

from contextlib import contextmanager
import json
import random
from threading import Event
from types import SimpleNamespace

import pytest

from site_package_sdk import LearningPrediction

from aichiver.crawl.learning import label_sampler as module
from aichiver.crawl.learning.label_sampler import LabelSampler
from aichiver.db.enums import LabelArm
from aichiver.learning.policy import LabelingPolicy
from tests.helpers.crawl import extract_page_features

PAGE = extract_page_features(
    "<main><p>Rosarium notes describe the characters and their school in readable detail.</p></main>"
)


def _policy(**changes) -> LabelingPolicy:
    values = dict(rate=0.03, epistemic=0.4, value=0.3, random=0.2, audit=0.1,
                  warm_labels=0, window=5000, max_pending=100)
    return LabelingPolicy(**{**values, **changes})


@pytest.fixture
def sampler_factory(tmp_path):
    created = []

    def build(policy: LabelingPolicy, *, seed: int = 0, sessions=None) -> LabelSampler:
        sampler = LabelSampler(
            learning=SimpleNamespace(append_log=lambda *_args: None), review=None,
            sessions=sessions, provider=SimpleNamespace(concurrency_limit=lambda: 0),
            policy=policy, checkpoint_path=tmp_path / "sampling.json", rng=random.Random(seed),
        )
        created.append(sampler)
        return sampler

    yield build
    for sampler in created:
        sampler.close()


def _prediction(rng: random.Random) -> LearningPrediction:
    value = rng.betavariate(0.3, 3)
    return LearningPrediction(
        value, epistemic=rng.random(), information=rng.random(), percentile=rng.random(), verify=value >= 0.5,
    )


def test_empty_sampler_waits_for_work_without_reading_policy(tmp_path):
    checked = Event()
    sampler = LabelSampler(
        learning=None, review=None, sessions=None,
        provider=SimpleNamespace(concurrency_limit=lambda: checked.set() or 1),
        policy=_policy(), checkpoint_path=tmp_path / "sampling.json",
    )
    try:
        assert not checked.wait(0.15)
    finally:
        sampler.close()


def test_arm_shares_follow_the_policy_on_a_synthetic_stream(sampler_factory) -> None:
    sampler = sampler_factory(_policy())
    stream = random.Random(7)
    arms = [sampler._choose(_prediction(stream))[0] for _ in range(30_000)]
    selected = [arm for arm in arms if arm is not None]
    rate = len(selected) / len(arms)
    assert 0.025 < rate < 0.035
    shares = {arm: selected.count(arm) / len(selected) for arm in LabelArm if arm not in {LabelArm.WARM, LabelArm.MANUAL}}
    assert shares[LabelArm.EPISTEMIC] == pytest.approx(0.4, abs=0.07)
    assert shares[LabelArm.VALUE] == pytest.approx(0.3, abs=0.07)
    assert shares[LabelArm.RANDOM] == pytest.approx(0.2, abs=0.05)
    assert shares[LabelArm.AUDIT] == pytest.approx(0.1, abs=0.05)


def test_overlapping_epistemic_and_value_rankings_keep_both_shares(sampler_factory) -> None:
    sampler = sampler_factory(_policy())
    stream = random.Random(3)
    arms = []
    for _ in range(30_000):
        score = stream.random()
        arms.append(sampler._choose(LearningPrediction(score, information=score, percentile=score))[0])
    assert arms.count(LabelArm.EPISTEMIC) / len(arms) == pytest.approx(0.4 * 0.03, rel=0.15)
    assert arms.count(LabelArm.VALUE) / len(arms) == pytest.approx(0.3 * 0.03, rel=0.15)


def test_propensities_are_one_for_ranked_arms_and_the_draw_rate_otherwise(sampler_factory) -> None:
    sampler = sampler_factory(_policy(), seed=3)
    stream = random.Random(11)
    seen = {}
    for _ in range(30_000):
        arm, propensity = sampler._choose(_prediction(stream))
        if arm is not None:
            seen.setdefault(arm, set()).add(round(propensity, 6))
    assert seen[LabelArm.EPISTEMIC] == seen[LabelArm.VALUE] == {1.0}
    assert seen[LabelArm.RANDOM] == {0.006}
    assert all(0 < value < 1 for value in seen[LabelArm.AUDIT])


def test_cold_predictions_use_only_the_random_and_audit_arms(sampler_factory) -> None:
    sampler = sampler_factory(_policy(rate=1.0, epistemic=0.0, value=0.0, random=1.0, audit=0.0))
    assert sampler._choose(LearningPrediction(0.9, 1.0, 1.0, None, verify=True)) == (LabelArm.RANDOM, 1.0)
    assert sampler._choose(LearningPrediction.unavailable()) == (None, 0.0)


def test_warm_up_labels_the_first_pages_and_survives_restart(sampler_factory, tmp_path, monkeypatch) -> None:
    state = SimpleNamespace(response_kind=None, learning_capture_id=None)
    monkeypatch.setattr(module, "lock_get_url_state_and_latest_capture", lambda _db, url_id: (state, url_id * 10))

    @contextmanager
    def sessions():
        yield SimpleNamespace(commit=lambda: None)

    sampler = sampler_factory(_policy(warm_labels=2), sessions=sessions)
    for url_id in (1, 2, 3):
        sampler.offer(url_id, url_id * 10, PAGE, LearningPrediction.unavailable())
    assert state.learning_capture_id == 30
    status = sampler.status_snapshot()
    assert status["warm_selected"] == 2 and status["counts"]["selected_warm"] == 2
    assert json.loads((tmp_path / "sampling.json").read_text()) == {"warm_selected": 2}
    # Restart keeps labeled warm-up slots; pages still queued at shutdown return theirs.
    sampler._warm_selected = 3
    sampler.close()
    assert sampler_factory(_policy(warm_labels=2)).status_snapshot()["warm_selected"] == 1


def test_stale_capture_is_not_marked_or_queued(sampler_factory, monkeypatch) -> None:
    state = SimpleNamespace(response_kind=None, learning_capture_id=None)
    monkeypatch.setattr(module, "lock_get_url_state_and_latest_capture", lambda _db, _url_id: (state, 99))

    @contextmanager
    def sessions():
        yield SimpleNamespace(commit=lambda: pytest.fail("a stale capture must not commit"))

    sampler = sampler_factory(_policy(warm_labels=5), sessions=sessions)
    sampler.offer(1, 10, PAGE, LearningPrediction.unavailable())
    assert state.learning_capture_id is None
    assert sampler.status_snapshot()["pending_labels"] == 0


def test_a_failed_warm_label_returns_its_warm_up_slot(sampler_factory, tmp_path, monkeypatch) -> None:
    state = SimpleNamespace(response_kind=None, learning_capture_id=None)
    monkeypatch.setattr(module, "lock_get_url_state_and_latest_capture", lambda _db, url_id: (state, url_id * 10))

    @contextmanager
    def sessions():
        yield SimpleNamespace(commit=lambda: None)

    def unavailable(_request):
        raise RuntimeError("provider down")

    sampler = sampler_factory(_policy(warm_labels=2), sessions=sessions)
    sampler.offer(1, 10, PAGE, LearningPrediction.unavailable())
    pending = sampler._queue.get_nowait()
    monkeypatch.setattr(sampler, "_skip_reason", lambda _pending: None)
    sampler.provider = SimpleNamespace(label=unavailable)
    sampler._label(pending)
    status = sampler.status_snapshot()
    assert status["warm_selected"] == 0 and status["counts"]["outcome_failed"] == 1
    assert json.loads((tmp_path / "sampling.json").read_text()) == {"warm_selected": 0}
