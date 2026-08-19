from __future__ import annotations

import pytest

from aichiver.execution_gates.url_policy import load_url_safety_policy
from aichiver.learning.discovery.policy import load_topic_learning_policy
from aichiver.learning.model.ftrl import HashedFtrlModel


def test_hashed_ftrl_updates_prediction_toward_reward() -> None:
    model = HashedFtrlModel(alpha=0.1, beta=1.0, l2=1.0)
    before = model.predict((17, 29))
    for _ in range(8):
        model.update((17, 29), 1.0)
    assert model.predict((17, 29)) > before
    assert model.update_count == 8


def test_url_safety_policy_loader_rejects_topic_learning_fields(tmp_path) -> None:
    path = tmp_path / "url-safety-policy.json"
    path.write_text(
        '{"version":"test","admit_threshold":60}',
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="unknown URL safety policy fields: admit_threshold",
    ):
        load_url_safety_policy(path)


def test_topic_learning_policy_loader_rejects_url_safety_fields(tmp_path) -> None:
    path = tmp_path / "topic-learning-policy.json"
    path.write_text(
        '{"version":"test","allowed_schemes":["http","https"]}',
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="unknown topic learning policy fields: allowed_schemes",
    ):
        load_topic_learning_policy(path)
