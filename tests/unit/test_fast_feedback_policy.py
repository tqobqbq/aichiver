from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from webarchiver.candidate_discovery.config import FastFeedbackProbabilities
from webarchiver.candidate_discovery.fast_feedback_policy import (
    FastFeedbackProbabilityController,
)


def test_probability_controller_updates_one_immutable_generation() -> None:
    controller = FastFeedbackProbabilityController(
        FastFeedbackProbabilities(0.9, 0.6, 0.1)
    )
    before = controller.snapshot()

    after = controller.update({"new": 0.25, "existing_fetched": 0.05})

    assert after.generation == before.generation + 1
    assert after.probabilities == FastFeedbackProbabilities(0.9, 0.25, 0.05)
    assert before.probabilities == FastFeedbackProbabilities(0.9, 0.6, 0.1)
    assert controller.update({}) is after


def test_probability_controller_rejects_partial_invalid_updates_atomically() -> None:
    controller = FastFeedbackProbabilityController(
        FastFeedbackProbabilities(0.9, 0.6, 0.1)
    )
    before = controller.snapshot()

    with pytest.raises(ValueError, match=r"new must be in \[0, 1\]"):
        controller.update({"existing_unfetched": 0.2, "new": 1.1})

    assert controller.snapshot() is before


def test_probability_readers_never_observe_a_mixed_generation() -> None:
    controller = FastFeedbackProbabilityController(
        FastFeedbackProbabilities(0.0, 0.0, 0.0)
    )

    def write() -> None:
        for index in range(500):
            value = float(index % 2)
            controller.update(FastFeedbackProbabilities(value, value, value).as_dict())

    def read() -> set[tuple[float, float, float]]:
        observed = set()
        for _ in range(1000):
            values = controller.snapshot().probabilities
            observed.add((values.existing_unfetched, values.new, values.existing_fetched))
        return observed

    with ThreadPoolExecutor(max_workers=5) as executor:
        writer = executor.submit(write)
        readers = [executor.submit(read) for _ in range(4)]
        writer.result()
        observed = set().union(*(reader.result() for reader in readers))

    assert observed <= {(0.0, 0.0, 0.0), (1.0, 1.0, 1.0)}
