from __future__ import annotations

import pytest

from tests.helpers.learning_features import link_features

from aichiver.learning.discovery.policy import load_topic_learning_policy
from aichiver.learning.model.ftrl import SparseFtrlModel
from aichiver.learning.model.schemas import HTML_LINK_EXTRACTOR_SCHEMA


def test_encoded_features_update_prediction_toward_reward() -> None:
    model = SparseFtrlModel(
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        alpha=0.1,
        beta=1.0,
        l2=1.0,
    )
    before = model.predict(link_features(17, 29))
    for _ in range(8):
        model.update(link_features(17, 29), 1.0)
    assert model.predict(link_features(17, 29)) > before
    assert model.update_count == 8


def test_topic_learning_policy_loader_rejects_url_safety_fields(tmp_path) -> None:
    path = tmp_path / "topic-learning-policy.json"
    path.write_text(
        '{"version":"test","allowed_schemes":["http","https"]}',
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="allowed_schemes: Unexpected keyword argument",
    ):
        load_topic_learning_policy(path)
