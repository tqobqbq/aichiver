from __future__ import annotations

import pytest

from aichiver.learning.value.trust import model_trust


def test_model_trust_multiplies_only_evidence_backed_components() -> None:
    assert model_trust(0.8, 0.5, 0.75, 0.9) == pytest.approx(0.27)
    assert model_trust(1.0, 0.0, 1.0, 1.0) == 0.0


def test_model_trust_clamps_each_component_before_multiplication() -> None:
    assert model_trust(2.0, 0.5, 2.0, 2.0) == 0.5
    assert model_trust(-1.0, 1.0, 1.0, 1.0) == 0.0


@pytest.mark.parametrize("value", (float("nan"), float("inf"), float("-inf")))
def test_non_finite_trust_inputs_are_rejected(value: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        model_trust(value, 1.0, 1.0, 1.0)
