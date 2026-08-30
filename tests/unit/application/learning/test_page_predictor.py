from __future__ import annotations

import hashlib
import json

import pytest

from site_package_sdk import FeatureVector

from aichiver.application.learning.page_predictor import (
    DurablePageModelPredictor,
)
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import (
    ModelFamilyName,
    create_model_family,
)
from aichiver.learning.model.ftrl import HashedFtrlModel
from aichiver.learning.model.schemas import PAGE_EXTRACTOR_SCHEMA


def test_missing_and_empty_page_checkpoints_are_unavailable(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "page-model.waft")
    predictor = DurablePageModelPredictor(store)

    assert predictor.predict_page(FeatureVector((1,))) is None
    store.save_family(create_model_family(ModelFamilyName.PAGE_DIRECT))
    assert predictor.predict_page(FeatureVector((1,))) is None


def test_predictor_loads_and_refreshes_only_complete_durable_generations(
    tmp_path,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "page-model.waft")
    family = create_model_family(ModelFamilyName.PAGE_DIRECT)
    family.update((2, 3), 1.0)
    first_manifest = store.save_family(family)
    predictor = DurablePageModelPredictor(store)

    first = predictor.predict_page(FeatureVector((2, 3)))
    assert first is not None
    assert first.lineage == first_manifest.lineage
    assert first.served_update_counter == 1

    family.update((5,), 0.0)
    second_manifest = store.save_family(family)
    second = predictor.predict_page(FeatureVector((2, 3)))
    assert second is not None
    assert second_manifest.generation == first_manifest.generation + 1
    assert second.served_update_counter == 2


@pytest.mark.parametrize(
    "damage",
    ("missing-member", "member-digest-mismatch", "corrupt-calibration"),
)
def test_incomplete_page_generation_invalidates_the_cached_predictor(
    tmp_path,
    damage: str,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "page-model.waft")
    family = create_model_family(ModelFamilyName.PAGE_DIRECT)
    family.update((7,), 1.0)
    store.save_family(family)
    predictor = DurablePageModelPredictor(store)
    assert predictor.predict_page(FeatureVector((7,))) is not None

    _damage_generation(store, damage=damage)

    assert predictor.predict_page(FeatureVector((7,))) is None


def test_tombstone_invalidates_an_already_cached_page_generation(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "page-model.waft")
    family = create_model_family(ModelFamilyName.PAGE_DIRECT)
    family.update((11,), 1.0)
    store.save_family(family)
    predictor = DurablePageModelPredictor(store)

    assert predictor.predict_page(FeatureVector((11,))) is not None

    store.invalidate_family(ModelFamilyName.PAGE_DIRECT)

    assert predictor.predict_page(FeatureVector((11,))) is None


def _damage_generation(
    store: FamilyCheckpointStore,
    *,
    damage: str,
) -> None:
    name = ModelFamilyName.PAGE_DIRECT
    member_path = store.member_path(name, 0)
    if damage == "missing-member":
        member_path.unlink()
        return
    if damage == "member-digest-mismatch":
        replacement = HashedFtrlModel(feature_schema=PAGE_EXTRACTOR_SCHEMA)
        replacement.update((999,), 1.0)
        replacement.save(member_path)
        return
    if damage == "corrupt-calibration":
        calibration_path = store.calibration_path(name)
        calibration_path.write_bytes(b"{}")
        manifest_path = store.manifest_path(name)
        payload = json.loads(manifest_path.read_text(encoding="ascii"))
        payload["calibration"]["digest"] = hashlib.sha256(b"{}").hexdigest()
        manifest_path.write_text(json.dumps(payload), encoding="ascii")
        return
    raise AssertionError(f"unknown damage: {damage}")
