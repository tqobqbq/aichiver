from __future__ import annotations

import pytest

from tests.helpers.learning_features import link_features

from aichiver.learning.model.calibration import CalibrationTelemetry
from aichiver.learning.model.ftrl import SparseFtrlModel
from aichiver.learning.model.schemas import (
    HTML_LINK_EXTRACTOR_SCHEMA,
    PAGE_EXTRACTOR_SCHEMA,
    ExtractorFeatureSchema,
)
from aichiver.learning.discovery.features import (
    FEATURE_INDEX_LIMIT,
    FeatureNamespace,
)
from aichiver.learning.feature_keys import (
    HTML_LINK_FEATURE_FAMILY,
    encode_feature_key,
)


def _model(
    *,
    feature_schema: ExtractorFeatureSchema = HTML_LINK_EXTRACTOR_SCHEMA,
    **state: object,
) -> SparseFtrlModel:
    return SparseFtrlModel(feature_schema=feature_schema, **state)


def test_confidence_is_zero_until_training_and_uses_feature_evidence() -> None:
    model = _model()
    cold = model.predict_with_confidence(link_features(17, 29))
    assert cold.expected_reward == pytest.approx(0.5)
    assert cold.confidence == 0.0
    assert cold.evidence_count == 0

    for _ in range(40):
        model.update(link_features(17, 29), 1.0)

    warm = model.predict_with_confidence(link_features(17, 29))
    assert warm.confidence > 0.0
    assert warm.evidence_count == 40
    assert model.predict_with_confidence(link_features(999_999)).confidence == 0.0


def test_confidence_stays_low_when_most_current_features_are_unseen() -> None:
    model = _model()
    for _ in range(100):
        model.update(link_features(1), 1.0)

    prediction = model.predict_with_confidence(link_features(*range(1, 102)))

    assert prediction.evidence_count == 0
    assert prediction.confidence < 0.001


def test_primary_channel_familiarity_cannot_hide_an_unseen_anchor() -> None:
    model = _model()
    structure = tuple(
        encode_feature_key(
            family=HTML_LINK_FEATURE_FAMILY,
            channel=int(FeatureNamespace.STRUCTURE),
            value=f"structure:{offset}",
        )
        for offset in (11, 12)
    )
    anchor = tuple(
        encode_feature_key(
            family=HTML_LINK_FEATURE_FAMILY,
            channel=int(FeatureNamespace.ANCHOR),
            value=f"anchor:{offset}",
        )
        for offset in (21, 22)
    )
    for _ in range(20):
        model.update(structure, 1.0)

    prediction = model.predict_with_confidence((*structure, *anchor))

    assert prediction.confidence == 0.0


def test_channel_support_is_not_weighted_by_feature_count() -> None:
    model = _model(update_count=40, independent_count=40, correct_count=40)
    structure_many = tuple(
        encode_feature_key(
            family=HTML_LINK_FEATURE_FAMILY,
            channel=int(FeatureNamespace.STRUCTURE),
            value=f"structure:{offset}",
        )
        for offset in range(101, 201)
    )
    anchor_many = tuple(
        encode_feature_key(
            family=HTML_LINK_FEATURE_FAMILY,
            channel=int(FeatureNamespace.ANCHOR),
            value=f"anchor:{offset}",
        )
        for offset in range(301, 401)
    )
    vector_with_many_structure = (*structure_many, anchor_many[0])
    vector_with_many_anchor = (structure_many[0], *anchor_many)
    model.feature_observations = {index: 8 for index in (*structure_many, *anchor_many)}

    first = model.predict_with_confidence(vector_with_many_structure)
    second = model.predict_with_confidence(vector_with_many_anchor)

    assert first.confidence == pytest.approx(second.confidence)


@pytest.mark.parametrize(
    "derived_namespace",
    (FeatureNamespace.LEXICON, FeatureNamespace.INTERACTION),
)
def test_derived_namespaces_do_not_create_confidence(
    derived_namespace: FeatureNamespace,
) -> None:
    model = _model()
    derived = encode_feature_key(
        family=HTML_LINK_FEATURE_FAMILY,
        channel=int(derived_namespace),
        value="derived:1",
    )
    unseen_structure = encode_feature_key(
        family=HTML_LINK_FEATURE_FAMILY,
        channel=int(FeatureNamespace.STRUCTURE),
        value="structure:2",
    )
    for _ in range(20):
        model.update((derived,), 1.0)

    prediction = model.predict_with_confidence((unseen_structure, derived))

    assert prediction.confidence == 0.0


def test_exact_feature_family_prevents_cross_schema_channel_aliasing() -> None:
    link_index = encode_feature_key(
        family=HTML_LINK_FEATURE_FAMILY,
        channel=int(FeatureNamespace.LEXICON),
        value="lexicon:7",
    )
    page = _model(feature_schema=PAGE_EXTRACTOR_SCHEMA)
    link = _model()

    with pytest.raises(ValueError, match="another extractor schema"):
        page.update((link_index,), 1.0)
    for _ in range(20):
        link.update((link_index,), 1.0)

    link_prediction = link.predict_with_confidence((link_index,))

    assert PAGE_EXTRACTOR_SCHEMA.support_channel_name(link_index) is None
    assert HTML_LINK_EXTRACTOR_SCHEMA.support_channel_name(link_index) is None
    assert link_prediction.confidence == 0.0


def test_calibration_telemetry_separates_reward_and_direction_metrics() -> None:
    telemetry = CalibrationTelemetry()

    assert telemetry.observe_update(
        expected_reward=0.2,
        confidence=0.25,
        reward=0.0,
        model_update_count=1,
    ) is True
    assert telemetry.observe_update(
        expected_reward=0.8,
        confidence=0.75,
        reward=1.0,
        model_update_count=2,
    ) is True
    assert telemetry.observe_update(
        expected_reward=None,
        confidence=None,
        reward=1.0,
        model_update_count=3,
    ) is False

    report = telemetry.report()
    assert report["total_updates"] == 3
    assert report["reward_paired_updates"] == 2
    assert report["reward_unpaired_updates"] == 1
    assert report["direction_paired_updates"] == 2
    assert report["direction_unpaired_updates"] == 1
    reward = report["reward"]
    assert reward["mae"] == pytest.approx(0.2)
    assert reward["mse"] == pytest.approx(0.04)
    direction = report["direction"]
    assert direction["accuracy"] == pytest.approx(1.0)
    assert direction["brier"] == pytest.approx(0.3125)
    assert direction["ece"] == pytest.approx(0.5)


def test_calibration_tracks_reward_and_direction_pairing_independently() -> None:
    telemetry = CalibrationTelemetry()

    assert telemetry.observe_update(
        expected_reward=0.2,
        confidence=None,
        reward=0.0,
        model_update_count=1,
    ) is False

    report = telemetry.report()
    assert report["reward_paired_updates"] == 1
    assert report["reward_unpaired_updates"] == 0
    assert report["direction_paired_updates"] == 0
    assert report["direction_unpaired_updates"] == 1


def test_invalid_reward_and_feature_indices_are_rejected() -> None:
    model = _model()

    for invalid_reward in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="reward must be finite"):
            model.update(link_features(1), invalid_reward)
    with pytest.raises(ValueError, match="feature index"):
        model.predict((-1,))
    with pytest.raises(ValueError, match="feature index"):
        model.update((FEATURE_INDEX_LIMIT,), 1.0)
    with pytest.raises(TypeError, match="feature index must be an integer"):
        model.predict((True,))
    with pytest.raises(TypeError, match="feature index must be an integer"):
        model.update((1.5,), 1.0)

    assert model.update_count == 0
