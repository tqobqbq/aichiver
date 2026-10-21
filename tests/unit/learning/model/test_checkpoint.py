from __future__ import annotations

import json

import pytest

from tests.helpers.learning_features import link_features, page_features

from aichiver.learning.model.checkpoint import (
    FORMAT_VERSION,
    PROFILE,
    FamilyCheckpointStore,
)
from aichiver.learning.model.families import (
    MODEL_FAMILY_NAMES,
    ModelFamilies,
    ModelFamily,
    ModelFamilyName,
)


def _trained_families() -> ModelFamilies:
    families = ModelFamilies.fresh()
    for offset, family in enumerate(families.all(), start=1):
        for sample in range(offset * 3):
            feature_keys = page_features if family.name is ModelFamilyName.PAGE_DIRECT else link_features
            features = feature_keys(offset, 100 + sample % 2)
            served = family.predict(features)
            family.update(
                features,
                float(sample % 2) if family.name.class_count == 1
                else (float(sample % 2), 0.0, float(1 - sample % 2)),
                sample_weight=0.5 + offset / 4,
                served_prediction=served,
            )
    return families


def _assert_family_equal(left: ModelFamily, right: ModelFamily) -> None:
    assert right.name is left.name
    assert right.lineage == left.lineage
    assert right.ensemble.bootstrap_phase == left.ensemble.bootstrap_phase
    assert right.ensemble.sample_count == left.ensemble.sample_count
    assert right.calibration.payload() == left.calibration.payload()
    for left_member, right_member in zip(
        left.ensemble.members,
        right.ensemble.members,
        strict=True,
    ):
        for left_coordinate, right_coordinate in zip(left_member.coordinates, right_member.coordinates, strict=True):
            assert right_coordinate.z == left_coordinate.z
            assert right_coordinate.n == left_coordinate.n
            assert right_coordinate.feature_observations == left_coordinate.feature_observations
            assert right_coordinate.correct_count == left_coordinate.correct_count
            assert right_coordinate.absolute_error_sum == left_coordinate.absolute_error_sum
        assert right_member.update_count == left_member.update_count
        assert right_member.independent_count == left_member.independent_count
    assert list(left.ensemble.feature_order) == list(right.ensemble.feature_order)
    assert left.ensemble.feature_bytes == right.ensemble.feature_bytes
    feature_keys = page_features if left.name is ModelFamilyName.PAGE_DIRECT else link_features
    assert right.predict(feature_keys(1, 2, 101)) == left.predict(feature_keys(1, 2, 101))


def _rewrite_header(
    store: FamilyCheckpointStore,
    family: ModelFamily,
    changes: dict[str, object],
) -> None:
    path = store.path(family.name)
    header, state = path.read_bytes().split(b"\n", 1)
    payload = json.loads(header)
    payload.update(changes)
    path.write_bytes(json.dumps(payload).encode() + b"\n" + state)


def test_each_family_roundtrips_through_one_file(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "learning")
    families = _trained_families()

    summaries = [store.save_family(family) for family in families.all()]

    assert sorted(path.name for path in store.directory.iterdir()) == [
        "link-direct.json",
        "link-discovery.json",
        "link-one-hop.json",
        "page-direct.json",
    ]
    for family, summary in zip(families.all(), summaries, strict=True):
        header = json.loads(store.path(family.name).read_bytes().split(b"\n")[0])
        assert (header["profile"], header["format_version"]) == (PROFILE, FORMAT_VERSION)
        assert store.read_summary(family.name) == summary
        assert summary.family is family.name
        assert summary.lineage == family.lineage
        assert summary.feature_schema_contract == family.ensemble.feature_schema.contract
        assert summary.feature_schema_version == family.ensemble.feature_schema.version
        assert summary.sample_count == family.update_counter
        assert summary.member_update_counts == family.ensemble.member_update_counts
        _assert_family_equal(family, store.load_family(family.name))


def test_summary_does_not_construct_models(tmp_path, monkeypatch) -> None:
    from aichiver.learning.model import checkpoint

    store = FamilyCheckpointStore(tmp_path / "learning")
    family = _trained_families().page_direct
    expected = store.save_family(family)
    monkeypatch.setattr(checkpoint, "create_model_family", lambda *_args: pytest.fail(
        "reading checkpoint metadata constructed a model",
    ))

    assert store.read_summary(family.name) == expected


def test_a_new_save_replaces_the_previous_checkpoint(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "learning")
    family = _trained_families().html_link_direct
    store.save_family(family)
    family.update(link_features(7), (1.0, 0.0, 0.0))

    store.save_family(family)

    assert [path.name for path in store.directory.iterdir()] == ["link-direct.json"]
    _assert_family_equal(family, store.load_family(family.name))


def test_loaded_family_continues_the_same_deterministic_bootstrap_sequence(
    tmp_path,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "learning")
    original = _trained_families().page_direct
    store.save_family(original)
    first = store.load_family(original.name)

    original.update(page_features(77), (1.0, 0.0, 0.0), sample_weight=0.8)
    first.update(page_features(77), (1.0, 0.0, 0.0), sample_weight=0.8)

    _assert_family_equal(original, first)


def test_missing_checkpoint_loads_fresh_and_has_no_summary(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "learning")

    for name in MODEL_FAMILY_NAMES:
        assert store.read_summary(name) is None
        assert store.load_family(name).update_counter == 0


def test_delete_family_removes_only_that_checkpoint(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "learning")
    families = _trained_families()
    for family in families.all():
        store.save_family(family)

    store.delete_family(families.page_direct.name)
    store.delete_family(families.page_direct.name)

    assert store.read_summary(families.page_direct.name) is None
    assert store.read_summary(families.html_link_direct.name) is not None


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("profile", "another-artifact"),
        ("format_version", FORMAT_VERSION - 1),
        ("family", "html_link_direct"),
        ("feature_schema", {"contract": "unknown"}),
        ("calibration_contract", "calibration-telemetry-v0"),
        ("bootstrap_contract", "another-schedule"),
        ("hyperparameters", [0.1, 1.0, 0.0, 1.0]),
        ("member_count", 5),
    ),
)
def test_contract_mismatch_starts_a_new_lineage(
    tmp_path,
    field: str,
    value: object,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "learning")
    family = _trained_families().page_direct
    store.save_family(family)
    _rewrite_header(store, family, {field: value})

    restored = store.load_family(family.name)

    assert restored.lineage != family.lineage
    assert restored.update_counter == 0
    with pytest.raises(ValueError, match="contract"):
        store.read_summary(family.name)


@pytest.mark.parametrize(
    "damage",
    ("truncated-state", "member-count", "calibration-total", "feature-index"),
)
def test_unusable_state_resets_only_its_family(tmp_path, damage: str) -> None:
    store = FamilyCheckpointStore(tmp_path / "learning")
    families = _trained_families()
    for family in families.all():
        store.save_family(family)
    damaged = families.page_direct
    path = store.path(damaged.name)
    header, state = path.read_bytes().split(b"\n", 1)
    payload = json.loads(state)
    if damage == "truncated-state":
        state = state[: len(state) // 2]
    else:
        if damage == "member-count":
            payload["members"].pop()
        elif damage == "calibration-total":
            payload["calibration"]["total_updates"] += 1
        else:
            member = next(item for coordinates in payload["members"] for item in coordinates if item["records"])
            member["records"][0][0] = -1
        state = json.dumps(payload).encode()
    path.write_bytes(header + b"\n" + state)

    restored = store.load_family(damaged.name)

    assert restored.lineage != damaged.lineage
    assert restored.update_counter == 0
    # The header alone still summarizes the last committed save.
    assert store.read_summary(damaged.name).lineage == damaged.lineage
    _assert_family_equal(
        families.html_link_direct,
        store.load_family(families.html_link_direct.name),
    )
