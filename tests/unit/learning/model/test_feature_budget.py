from __future__ import annotations

import pytest

from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import ModelFamilyName, create_model_family
from tests.helpers.learning_features import link_features


def _all_coordinates(family):
    return tuple(coordinate for member in family.ensemble.members for coordinate in member.coordinates)


def test_feature_budget_reclaims_all_classes_and_members_with_exact_identity() -> None:
    family = create_model_family(ModelFamilyName.HTML_LINK_DIRECT, max_features=2)
    for value in (1, 2, 1, 3):
        family.update(link_features(value), (0.0, 1.0, 0.0))

    assert family.ensemble.feature_count == 2
    assert list(family.ensemble.feature_order) == list(link_features(1, 3))
    evicted = link_features(2)[0]
    for coordinate in _all_coordinates(family):
        assert evicted not in coordinate.z
        assert evicted not in coordinate.n
        assert evicted not in coordinate.feature_observations
    assert family.predict((evicted,)).class_probabilities == pytest.approx((1 / 3,) * 3)


def test_byte_budget_is_shared_across_every_class_and_member() -> None:
    family = create_model_family(ModelFamilyName.HTML_LINK_DIRECT, max_feature_bytes=1000)
    for value in range(8):
        family.update(link_features(value), (1.0, 0.0, 0.0))
        assert family.ensemble.feature_bytes <= 1000
    # Even short exact keys have nine sets of numerical parameters.
    assert family.ensemble.feature_count < 8


def test_explicit_term_eviction_drops_model_parameters_without_affecting_other_terms() -> None:
    family = create_model_family(ModelFamilyName.HTML_LINK_DIRECT)
    for _ in range(10):
        family.update(link_features(1, 2), (1.0, 0.0, 0.0))
    retained = family.predict(link_features(2))
    family.discard_features(link_features(1))
    assert family.predict(link_features(2)) == retained
    assert family.predict(link_features(1)).class_probabilities == pytest.approx((1 / 3,) * 3)
    assert family.ensemble.feature_count == 1


def test_checkpoint_preserves_soft_counts_and_future_eviction_order(tmp_path) -> None:
    family = create_model_family(ModelFamilyName.HTML_LINK_DIRECT, max_features=2)
    for value in (1, 2, 1):
        family.update(link_features(value), (0.0, 1.0, 0.0), independent_label=False)
    store = FamilyCheckpointStore(tmp_path)
    store.save_family(family)
    summary = store.read_summary(family.name)
    assert (summary.independent_updates, summary.soft_updates) == (0, 3)
    assert summary.feature_count == 2
    assert summary.feature_bytes == family.ensemble.feature_bytes
    loaded = store.load_family(family.name)
    assert loaded.lineage == family.lineage
    assert loaded.calibration.payload() == family.calibration.payload()
    for model in (family, loaded):
        model.update(link_features(3), (1.0, 0.0, 0.0))
    assert loaded.predict(link_features(1, 2, 3)) == family.predict(link_features(1, 2, 3))
    assert list(loaded.ensemble.feature_order) == list(family.ensemble.feature_order) == list(link_features(1, 3))
    assert loaded.ensemble.feature_bytes == family.ensemble.feature_bytes
