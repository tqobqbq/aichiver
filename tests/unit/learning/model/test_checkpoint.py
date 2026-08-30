from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import aichiver.learning.model.checkpoint as checkpoint_module
from aichiver.learning.model.checkpoint import (
    MANIFEST_FORMAT_VERSION,
    MANIFEST_PROFILE,
    FamilyCheckpointStore,
    FamilyCheckpointUnavailable,
)
from aichiver.learning.model.families import (
    MODEL_FAMILY_NAMES,
    ModelFamilies,
    feature_schema_for_family,
)
from aichiver.learning.model.ftrl import (
    FTRL_STATE_FORMAT_VERSION,
    HashedFtrlModel,
)


def _trained_families() -> ModelFamilies:
    families = ModelFamilies.fresh()
    for offset, family in enumerate(families.all(), start=1):
        for sample in range(offset * 3):
            features = (offset, 100 + sample % 2)
            served = family.predict(features)
            family.update(
                features,
                float(sample % 2),
                sample_weight=0.5 + offset / 4,
                served_prediction=served,
            )
    return families


def _assert_family_equal(left, right) -> None:
    assert right.name is left.name
    assert right.lineage == left.lineage
    assert right.checkpoint_generation == left.checkpoint_generation
    assert right.ensemble.bootstrap_seed == left.ensemble.bootstrap_seed
    assert right.ensemble.feature_schema == left.ensemble.feature_schema
    assert right.ensemble.sample_count == left.ensemble.sample_count
    assert right.calibration.report() == left.calibration.report()
    for left_member, right_member in zip(
        left.ensemble.members,
        right.ensemble.members,
        strict=True,
    ):
        assert right_member.update_count == left_member.update_count
        assert right_member.correct_count == left_member.correct_count
        assert right_member.feature_observations == left_member.feature_observations
        assert right_member.predict((1, 2, 101)) == pytest.approx(
            left_member.predict((1, 2, 101)),
            rel=1e-6,
        )


def _damage_generation(
    store: FamilyCheckpointStore,
    *,
    damage: str,
) -> None:
    name = MODEL_FAMILY_NAMES[0]
    member_path = store.member_path(name, 0)
    if damage == "missing-member":
        member_path.unlink()
        return
    if damage == "member-digest-mismatch":
        replacement = HashedFtrlModel(
            feature_schema=feature_schema_for_family(name)
        )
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


def test_family_checkpoint_paths_and_roundtrip_are_independent(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "learning-frontier-v1.waft")
    families = _trained_families()

    manifests = store.save_all(families)
    restored = store.load_all()

    assert tuple(item.family for item in manifests) == MODEL_FAMILY_NAMES
    assert all(item.generation == 1 for item in manifests)
    assert [item.feature_schema_digest for item in manifests] == [
        feature_schema_for_family(name).digest for name in MODEL_FAMILY_NAMES
    ]
    assert all(
        item.ftrl_state_format_version == FTRL_STATE_FORMAT_VERSION
        for item in manifests
    )
    assert all(item.path.exists() for item in manifests)
    assert tuple(
        store.read_manifest(name) for name in MODEL_FAMILY_NAMES
    ) == manifests
    assert all(family.checkpoint_generation == 1 for family in families.all())
    assert store.member_path(MODEL_FAMILY_NAMES[0], 0).name == (
        "learning-frontier-v1.page-direct.member-0.waft"
    )
    assert store.calibration_path(MODEL_FAMILY_NAMES[1]).name == (
        "learning-frontier-v1.link-direct.calibration.json"
    )
    assert store.manifest_path(MODEL_FAMILY_NAMES[2]).name == (
        "learning-frontier-v1.link-one-hop.manifest.json"
    )
    for original, loaded in zip(families.all(), restored.all(), strict=True):
        _assert_family_equal(original, loaded)


def test_missing_manifest_has_no_durable_status(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")

    assert store.read_manifest(MODEL_FAMILY_NAMES[0]) is None


def test_family_invalidation_atomically_hides_only_that_checkpoint(
    tmp_path,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    families = _trained_families()
    manifests = store.save_all(families)

    unavailable = store.invalidate_family(families.page_direct.name)
    store.member_path(families.page_direct.name, 0).unlink()
    store.calibration_path(families.page_direct.name).unlink()

    assert type(unavailable) is FamilyCheckpointUnavailable
    assert store.read_manifest(families.page_direct.name) == unavailable
    assert store.load_family(families.page_direct.name).lineage != (
        families.page_direct.lineage
    )
    assert store.read_manifest(families.html_link_direct.name) == manifests[1]
    assert (
        store.read_manifest(families.html_link_one_hop_expansion.name)
        == manifests[2]
    )


@pytest.mark.parametrize(
    "damage",
    ("missing-member", "member-digest-mismatch", "corrupt-calibration"),
)
def test_manifest_is_committed_only_for_a_complete_loadable_generation(
    tmp_path,
    damage: str,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    families = _trained_families()
    manifests = store.save_all(families)
    _damage_generation(store, damage=damage)

    with pytest.raises(ValueError):
        store.read_manifest(MODEL_FAMILY_NAMES[0])

    assert store.read_manifest(families.html_link_direct.name) == manifests[1]
    assert (
        store.read_manifest(families.html_link_one_hop_expansion.name)
        == manifests[2]
    )


def test_loaded_family_continues_the_same_deterministic_bootstrap_sequence(
    tmp_path,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    original = _trained_families().page_direct
    store.save_family(original)
    first = store.load_family(original.name)
    second = store.load_family(original.name)

    first.update((77,), 1.0, sample_weight=0.8)
    second.update((77,), 1.0, sample_weight=0.8)

    assert first.ensemble.sample_count == second.ensemble.sample_count
    assert first.ensemble.member_update_counts == second.ensemble.member_update_counts
    for left, right in zip(first.ensemble.members, second.ensemble.members, strict=True):
        assert left.z == right.z
        assert left.n == right.n
        assert left.feature_observations == right.feature_observations


def test_generation_advances_only_after_manifest_commit(tmp_path, monkeypatch) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    family = _trained_families().page_direct

    def fail_manifest(_path: Path, _payload: dict[str, object]) -> None:
        raise OSError("injected manifest failure")

    monkeypatch.setattr(checkpoint_module, "_atomic_json_write", fail_manifest)
    with pytest.raises(OSError, match="injected"):
        store.save_family(family)

    assert family.checkpoint_generation == 0
    assert not store.manifest_path(family.name).exists()


@pytest.mark.parametrize("corrupt_artifact", ("member", "calibration", "manifest"))
def test_corrupt_artifact_resets_only_its_family(
    tmp_path,
    corrupt_artifact: str,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    families = _trained_families()
    store.save_all(families)
    damaged = families.page_direct
    preserved = families.html_link_direct

    if corrupt_artifact == "member":
        store.member_path(damaged.name, 1).write_bytes(b"corrupt")
    elif corrupt_artifact == "calibration":
        store.calibration_path(damaged.name).write_text("{}", encoding="utf-8")
    else:
        payload = json.loads(
            store.manifest_path(damaged.name).read_text(encoding="utf-8")
        )
        payload["family_model_digest"] = "0" * 64
        store.manifest_path(damaged.name).write_text(
            json.dumps(payload),
            encoding="utf-8",
        )

    restored = store.load_all()

    assert restored.page_direct.lineage != damaged.lineage
    assert restored.page_direct.update_counter == 0
    assert restored.page_direct.checkpoint_generation == 0
    assert restored.html_link_direct.lineage == preserved.lineage
    assert restored.html_link_direct.update_counter == preserved.update_counter
    assert restored.html_link_one_hop_expansion.lineage == (
        families.html_link_one_hop_expansion.lineage
    )


def test_recursively_nested_manifest_resets_only_its_family(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    families = _trained_families()
    store.save_all(families)
    damaged = families.page_direct
    preserved = families.html_link_direct
    store.manifest_path(damaged.name).write_text(
        "[" * 2_000 + "0" + "]" * 2_000,
        encoding="ascii",
    )

    restored = store.load_all()

    assert restored.page_direct.lineage != damaged.lineage
    assert restored.page_direct.update_counter == 0
    assert restored.html_link_direct.lineage == preserved.lineage


def test_recursively_nested_calibration_resets_only_its_family(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    families = _trained_families()
    store.save_all(families)
    damaged = families.page_direct
    preserved = families.html_link_direct
    calibration_path = store.calibration_path(damaged.name)
    nested = "[" * 2_000 + "0" + "]" * 2_000
    calibration_path.write_text(nested, encoding="ascii")
    manifest_path = store.manifest_path(damaged.name)
    manifest = json.loads(manifest_path.read_text(encoding="ascii"))
    manifest["calibration"]["digest"] = hashlib.sha256(  # type: ignore[index]
        nested.encode("ascii")
    ).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="ascii")

    restored = store.load_all()

    assert restored.page_direct.lineage != damaged.lineage
    assert restored.page_direct.update_counter == 0
    assert restored.html_link_direct.lineage == preserved.lineage


def test_duplicate_manifest_key_cannot_shadow_corruption(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    family = _trained_families().page_direct
    manifest = store.save_family(family)
    payload = manifest.path.read_text(encoding="ascii").replace(
        f'"profile":"{MANIFEST_PROFILE}"',
        f'"profile":"corrupt","profile":"{MANIFEST_PROFILE}"',
        1,
    )
    manifest.path.write_text(payload, encoding="ascii")

    restored = store.load_family(family.name)

    assert restored.lineage != family.lineage
    assert restored.update_counter == 0


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("profile", "unknown"),
        ("format_version", MANIFEST_FORMAT_VERSION + 1),
        ("member_count", 2),
        ("bootstrap_contract", "unknown"),
        ("feature_schema_contract", "unknown"),
        ("feature_schema_version", 999),
        ("feature_schema_digest", "0" * 64),
        ("ftrl_state_format_version", FTRL_STATE_FORMAT_VERSION + 1),
        ("calibration_contract", "unknown"),
    ),
)
def test_manifest_contract_mismatch_starts_a_new_lineage(
    tmp_path,
    field: str,
    value: object,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    family = _trained_families().page_direct
    store.save_family(family)
    path = store.manifest_path(family.name)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload[field] = value
    path.write_text(json.dumps(payload), encoding="utf-8")

    restored = store.load_family(family.name)

    assert restored.lineage != family.lineage
    assert restored.update_counter == 0


def test_manifest_is_strict_and_does_not_trust_artifact_paths(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    family = _trained_families().page_direct
    manifest = store.save_family(family)
    payload = json.loads(manifest.path.read_text(encoding="utf-8"))
    assert payload["profile"] == MANIFEST_PROFILE
    assert payload["format_version"] == MANIFEST_FORMAT_VERSION
    payload["members"][0]["filename"] = "../outside.waft"
    manifest.path.write_text(json.dumps(payload), encoding="utf-8")

    restored = store.load_family(family.name)

    assert restored.lineage != family.lineage
    assert restored.update_counter == 0


def test_manifest_unknown_field_is_rejected(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    family = _trained_families().page_direct
    manifest = store.save_family(family)
    payload = json.loads(manifest.path.read_text(encoding="utf-8"))
    payload["unexpected"] = True
    manifest.path.write_text(json.dumps(payload), encoding="utf-8")

    restored = store.load_family(family.name)

    assert restored.lineage != family.lineage
    assert restored.update_counter == 0


def test_store_rejects_a_family_with_different_hyperparameters(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path / "model.waft")
    families = ModelFamilies.fresh()
    families.page_direct.ensemble.members[0].alpha = 0.1

    with pytest.raises(ValueError, match="hyperparameters"):
        store.save_family(families.page_direct)
