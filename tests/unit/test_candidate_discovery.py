from __future__ import annotations

import pytest

from webarchiver.ai.online_model import HashedFtrlModel
from webarchiver.candidate_discovery.config import (
    FastFeedbackProbabilities,
    policy_from_json,
)
from webarchiver.candidate_discovery.fast_feedback import FastFeedbackLane
from webarchiver.candidate_discovery.pending import PendingTrainingFeatureCache


def _policy(**overrides):
    return policy_from_json({"version": "test", **overrides})


def test_fast_lane_push_pop_and_duplicate_rejection() -> None:
    lane = FastFeedbackLane(capacity=2)
    assert lane.push(7) is True
    assert lane.push(7) is False
    assert lane.push(8) is True
    assert lane.push(9) is False
    first = lane.pop_ticket()
    second = lane.pop_ticket()
    assert first is not None and first.url_id == 7
    assert second is not None and second.url_id == 8
    assert lane.pop_ticket() is None


def test_fast_lane_prepare_finishes_before_id_becomes_visible() -> None:
    lane = FastFeedbackLane(capacity=1)
    observed: list[object] = []

    def prepare() -> int:
        observed.append(lane.pop_ticket())
        return 1

    assert lane.push(7, prepare=prepare) is True
    assert observed == [None]
    ticket = lane.pop_ticket()
    assert ticket is not None and ticket.url_id == 7 and ticket.attempt_id == 1


def test_pending_training_cache_evicts_oldest_by_capacity() -> None:
    cache = PendingTrainingFeatureCache(
        policy=_policy(max_pending_training_features=3, pending_training_ttl_seconds=60)
    )
    cache.put(1, x=(1,))
    cache.put(2, x=(2,))
    cache.put(3, x=(3, 3, 1))
    cache.put(4, x=(4,))

    assert cache.pop(1) is None
    assert cache.pop(2) is not None
    row = cache.pop(3)
    assert row is not None and row.x == (1, 3)
    assert cache.pop(4) is not None


def test_pending_training_cache_preserves_served_prediction_snapshot() -> None:
    cache = PendingTrainingFeatureCache(policy=_policy(max_pending_training_features=3))
    cache.put(1, x=(1,), served_expected_reward=0.75, served_confidence=0.25)
    row = cache.pop(1)
    assert row is not None
    assert row.served_expected_reward == pytest.approx(0.75)
    assert row.served_confidence == pytest.approx(0.25)


def test_pending_training_cache_matches_attempt_token() -> None:
    cache = PendingTrainingFeatureCache(policy=_policy(max_pending_training_features=3))
    first = cache.put(1, x=(1,))
    assert first is not None
    assert cache.put(1, x=(2,)) is None
    assert cache.pop(1, attempt_id=first.attempt_id + 1) is None
    assert cache.pop(1, attempt_id=first.attempt_id) == first


def test_hashed_ftrl_updates_prediction_toward_reward() -> None:
    model = HashedFtrlModel(alpha=0.1, beta=1.0, l2=1.0)
    before = model.predict((17, 29))
    for _ in range(8):
        model.update((17, 29), 1.0)
    assert model.predict((17, 29)) > before
    assert model.update_count == 8


def test_policy_accepts_and_serializes_feedback_probabilities() -> None:
    probabilities = FastFeedbackProbabilities(0.2, 0.4, 0.6)
    policy = _policy(fast_feedback_probabilities=probabilities.as_dict())
    assert policy.fast_feedback_probabilities == probabilities


@pytest.mark.parametrize("value", [1.5, -0.1, float("nan"), float("inf"), "0.5", True])
def test_policy_rejects_invalid_fast_feedback_probabilities(value: object) -> None:
    probabilities = {
        "existing_unfetched": 0.9,
        "new": value,
        "existing_fetched": 0.9,
    }
    with pytest.raises(ValueError, match=r"new must be in \[0, 1\]"):
        policy_from_json({"fast_feedback_probabilities": probabilities})


def test_policy_requires_all_fast_feedback_probability_classes() -> None:
    with pytest.raises(ValueError, match="missing fields: existing_fetched"):
        policy_from_json(
            {
                "fast_feedback_probabilities": {
                    "existing_unfetched": 0.9,
                    "new": 0.9,
                }
            }
        )


def test_policy_rejects_removed_url_learning_fields() -> None:
    with pytest.raises(ValueError, match="unknown URL filter policy fields"):
        policy_from_json({"version": "test", "asset_suffixes": []})
