from __future__ import annotations

from contextlib import contextmanager
import json
import random
from threading import Event
from types import SimpleNamespace

import pytest

from site_package_sdk import LearningPrediction

from aichiver.authoring.llm import AuthoringProcessCancelled
from aichiver.crawl.learning import label_sampler as module
from aichiver.crawl.learning.label_sampler import LabelSampler
from aichiver.db.enums import LabelArm
from aichiver.learning.policy import LabelingPolicy
from tests.helpers.crawl import extract_page_features

PAGE = extract_page_features(
    "<main><p>Rosarium notes describe the characters and their school in readable detail.</p></main>"
)


def _policy(**changes) -> LabelingPolicy:
    rate = changes.get("rate", 0.03)
    values = dict(
        rate=rate, min_rate=changes.get("min_rate", rate),
        value=0.6, random=0.3, audit=0.1, warm_labels=0, window=5000, max_pending=100,
    )
    return LabelingPolicy(**{**values, **changes})


@pytest.fixture
def sampler_factory(tmp_path):
    created = []

    def build(policy: LabelingPolicy, *, seed: int = 0, sessions=None, learning=None) -> LabelSampler:
        sampler = LabelSampler(
            learning=learning or SimpleNamespace(append_log=lambda *_args: None), review=None,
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
    return LearningPrediction(value, percentile=rng.random(), verify=value >= 0.5)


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
    assert shares[LabelArm.VALUE] == pytest.approx(0.6, abs=0.07)
    assert shares[LabelArm.RANDOM] == pytest.approx(0.3, abs=0.05)
    assert 0 < shares[LabelArm.AUDIT] <= 0.15


def test_random_and_audit_have_access_to_high_scores_and_log_their_arm_probabilities(sampler_factory) -> None:
    sampler = sampler_factory(_policy(rate=0.2, window=100), seed=3)
    stream = random.Random(11)
    for _ in range(400):
        sampler._choose(LearningPrediction(stream.random() * 0.1, 0.1))
    high = LearningPrediction(0.9, 1.0, verify=True, disagreement=0.9)
    for _ in range(100):
        sampler._choose(high)
    counts = {}
    expected = {LabelArm.RANDOM: 0.06, LabelArm.AUDIT: 0.02, LabelArm.VALUE: 0.12}
    for _ in range(4000):
        arm, probability = sampler._choose(high)
        if arm is not None:
            assert probability == pytest.approx(expected[arm])
            counts[arm] = counts.get(arm, 0) + 1
    assert counts[LabelArm.RANDOM] / 4000 == pytest.approx(0.06, abs=0.012)
    assert counts[LabelArm.AUDIT] / 4000 == pytest.approx(0.02, abs=0.009)
    assert 0 < counts[LabelArm.VALUE] <= 0.12 * 4000 + 12


def test_tied_window_fills_only_the_fractional_top_slots() -> None:
    ring = module._Ring(10)
    for score in [0.1] * 5 + [0.5] * 4 + [0.9]:
        ring.add(score)
    assert ring.tail_probability(0.1, 0.2) == 0.0
    assert ring.tail_probability(0.5, 0.2) == 0.25
    assert ring.tail_probability(0.9, 0.2) == 1.0


def test_adaptive_rate_decays_with_convergence_and_wakes_on_disagreement(sampler_factory) -> None:
    metrics = [80, 0.20]
    learning = SimpleNamespace(
        append_log=lambda *_args: None,
        convergence_metrics=lambda: tuple(metrics),
    )
    policy = _policy(rate=0.01, min_rate=0.001, warm_labels=80, decay_half_labels=180, disagreement_wakeup=0.45)
    sampler = sampler_factory(policy, learning=learning)
    assert sampler.current_rate() == pytest.approx(0.01)

    metrics[:] = [440, 0.03]  # 2 half-lives past warm-up + stabilized weights
    decayed = sampler.current_rate()
    assert 0.001 < decayed < 0.003

    # A rare disagreement has first claim on accumulated active budget.
    sampler._warm_selected = 80
    for _ in range(2000):
        sampler._acq.add(0.1)
    arm, prop = sampler._choose(LearningPrediction(0.3, 0.5, acquisition=0.2, disagreement=0.55), apex_id=42)
    assert arm is LabelArm.VALUE and prop == pytest.approx(1.0 - policy.random * decayed)
    assert sampler.status_snapshot()["counts"]["wakeup_disagreement"] == 1


def test_per_apex_cap_prevents_single_site_from_monopolizing_active_budget(sampler_factory) -> None:
    policy = _policy(rate=1.0, value=1.0, random=0.0, audit=0.0, window=10, max_active_per_apex=2)
    sampler = sampler_factory(policy)
    high = LearningPrediction(0.5, 0.99, acquisition=0.9, disagreement=0.6)
    assert all(sampler._choose(high, apex_id=7)[0] == LabelArm.VALUE for _ in range(2))
    arm7, _ = sampler._choose(high, apex_id=7)
    assert arm7 is not LabelArm.VALUE
    arm8, _ = sampler._choose(high, apex_id=8)
    assert arm8 is LabelArm.VALUE
    for _ in range(7):
        sampler._choose(high, apex_id=8)
    assert sampler._choose(high, apex_id=7)[0] is LabelArm.VALUE


def test_the_value_arm_waits_for_a_window_and_unscored_pages_are_skipped(sampler_factory) -> None:
    sampler = sampler_factory(_policy(rate=1.0, min_rate=1.0, value=0.0, random=1.0, audit=0.0))
    assert sampler._choose(LearningPrediction(0.9, 1.0, verify=True)) == (LabelArm.RANDOM, 1.0)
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
    checkpoint = tmp_path / "sampling.json"
    assert not checkpoint.exists()
    sampler._finish(sampler._queue.get_nowait(), "irrelevant", persisted=True)
    assert json.loads(checkpoint.read_text())["warm_selected"] == 1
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


@pytest.mark.parametrize(("error", "outcome"), [(RuntimeError, "failed"), (AuthoringProcessCancelled, "cancelled")])
def test_unsettled_warm_label_returns_its_warm_up_slot(sampler_factory, tmp_path, monkeypatch, error, outcome) -> None:
    state = SimpleNamespace(response_kind=None, learning_capture_id=None)
    monkeypatch.setattr(module, "lock_get_url_state_and_latest_capture", lambda _db, url_id: (state, url_id * 10))

    @contextmanager
    def sessions():
        yield SimpleNamespace(commit=lambda: None)

    def unavailable(_request):
        raise error("label interrupted")

    sampler = sampler_factory(_policy(warm_labels=2), sessions=sessions)
    sampler.offer(1, 10, PAGE, LearningPrediction.unavailable())
    pending = sampler._queue.get_nowait()
    monkeypatch.setattr(sampler, "_skip_reason", lambda _pending: None)
    sampler.provider = SimpleNamespace(label=unavailable)
    sampler._label(pending)
    status = sampler.status_snapshot()
    assert status["warm_selected"] == 0 and status["counts"][f"outcome_{outcome}"] == 1
    assert status["counts"].get("label_failures", 0) == int(outcome == "failed")
    assert not (tmp_path / "sampling.json").exists()


def test_stratified_warm_up_reserves_half_budget_for_high_signal_pages(sampler_factory, monkeypatch) -> None:
    state = SimpleNamespace(response_kind=None, learning_capture_id=None)
    monkeypatch.setattr(module, "lock_get_url_state_and_latest_capture", lambda _db, url_id: (state, url_id * 10))

    @contextmanager
    def sessions():
        yield SimpleNamespace(commit=lambda: None)

    sampler = sampler_factory(_policy(rate=0.001, warm_labels=4, max_pending=20), sessions=sessions, seed=42)
    low = LearningPrediction(0.001, percentile=0.2)
    high = LearningPrediction(0.2, percentile=0.95)
    # Offer 5 low-signal pages: only broad_cap=2 should be admitted
    for url_id in range(1, 6):
        sampler.offer(url_id, url_id * 10, PAGE, low)
    assert sampler.status_snapshot()["warm_selected"] == 2
    # High-signal pages fill the remaining 2 warm slots
    for url_id in (10, 11, 12):
        sampler.offer(url_id, url_id * 10, PAGE, high)
    assert sampler.status_snapshot()["warm_selected"] == 4


def test_warm_signal_uses_direct_probability_percentile_and_keywords_only(sampler_factory) -> None:
    sampler = sampler_factory(_policy(warm_labels=8, random=0.0, value=0.9))
    low = LearningPrediction(0.01, 0.2, discovery=0.99)
    assert sampler._choose_with_strata(low) == (LabelArm.WARM, 1.0, True)
    for prediction, keyword_score in (
        (low, 1.0),
        (LearningPrediction(0.05, 0.2), 0.0),
        (LearningPrediction(0.01, 0.85), 0.0),
    ):
        assert sampler._choose_with_strata(prediction, keyword_score=keyword_score) == (LabelArm.WARM, 1.0, False)


def test_priority_queue_protects_random_and_evicts_lower_priority_when_full(sampler_factory, monkeypatch) -> None:
    q = module._PendingQueue(maxsize=2)
    low_warm = module._Pending(1, 10, PAGE, LearningPrediction(0.01, 0.2), LabelArm.WARM, 0.99, warm_broad=True)
    high_val = module._Pending(2, 20, PAGE, LearningPrediction(0.5, 0.95, acquisition=0.8), LabelArm.VALUE, 0.1)
    rand = module._Pending(3, 30, PAGE, LearningPrediction(0.01, 0.1), LabelArm.RANDOM, 0.003)
    assert q.put_or_replace(low_warm) == (True, None)
    assert q.put_or_replace(high_val) == (True, None)
    accepted, evicted = q.put_or_replace(rand)
    assert accepted and evicted is low_warm
    assert q.get_nowait() is rand
    assert q.get_nowait() is high_val


def test_disagreement_wake_does_not_poison_normal_value_selection_or_cliff_rate(sampler_factory) -> None:
    metrics = [82, 0.002]
    learning = SimpleNamespace(
        append_log=lambda *_args: None,
        convergence_metrics=lambda: tuple(metrics),
    )
    policy = _policy(
        rate=0.05, min_rate=0.003, warm_labels=80, decay_half_labels=300,
        window=1000, disagreement_wakeup=0.45,
    )
    sampler = sampler_factory(policy, learning=learning, seed=7)
    # Right after warm-up, rate should NOT collapse by 50% due to a tiny single-step delta_w.
    assert sampler.current_rate() > 0.048

    sampler._warm_selected = 80
    # Inject 5 disagreement wakes during warm-up + 200 low-acq background pages.
    for _ in range(5):
        sampler._choose(LearningPrediction(0.8, 0.999, acquisition=0.6, disagreement=0.75))
    for _ in range(200):
        sampler._choose(LearningPrediction(0.001, 0.2, acquisition=0.01, disagreement=0.01))
    # Normal high-acquisition page (without wake) must still be selectable by VALUE arm!
    chosen = [
        sampler._choose(LearningPrediction(0.2, 0.99, acquisition=0.4, disagreement=0.05), apex_id=100 + i)[0]
        for i in range(20)
    ]
    assert LabelArm.VALUE in chosen


def test_log_preserves_prelabel_scores_and_discovery_only_outcome(sampler_factory) -> None:
    logged = []
    learner = SimpleNamespace(append_log=lambda name, entry: logged.append((name, entry)))
    sampler = sampler_factory(_policy(), learning=learner)
    prediction = LearningPrediction(0.1, strong=0.01, discovery=0.9)
    pending = module._Pending(1, 2, PAGE, prediction, LabelArm.RANDOM, 0.02)
    sampler._finish(pending, "abstain", persisted=True, discovery="useful")
    name, entry = logged[0]
    assert name == "label-decisions.jsonl"
    assert (entry["value"], entry["strong"], entry["discovery"]) == (0.1, 0.01, 0.9)
    assert (entry["outcome"], entry["discovery_outcome"]) == ("abstain", "useful")
