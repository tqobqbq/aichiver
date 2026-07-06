from __future__ import annotations

import struct

import pytest

from webarchiver.ai import online_model
from webarchiver.ai.online_model import MODEL, HashedFtrlModel
from webarchiver.candidate_discovery.features import HASH_DIM


def _trained_model(**hyperparams) -> HashedFtrlModel:
    model = HashedFtrlModel(**hyperparams)
    for _ in range(5):
        model.update((17, 29), 1.0)
        model.update((41,), 0.0)
    return model


def test_waft_file_roundtrip_restores_predictions_and_update_count(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft"
    original = _trained_model()
    original.save(path)

    restored = HashedFtrlModel()
    assert restored.load(path) is True
    assert restored.update_count == original.update_count == 10
    # weights are quantized to f32 on disk; predictions match to f32 precision
    assert restored.predict((17, 29)) == pytest.approx(original.predict((17, 29)), rel=1e-6)
    assert restored.predict((41,)) == pytest.approx(original.predict((41,)), rel=1e-6)
    # a second save/load cycle is an exact fixpoint
    first_blob = path.read_bytes()
    restored.save(path)
    assert path.read_bytes() == first_blob


def test_waft_load_rejects_mismatched_header_and_starts_fresh(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft"
    _trained_model().save(path)

    # hyperparameter mismatch: the persisted weights are meaningless -> refuse
    assert HashedFtrlModel(alpha=0.5).load(path) is False

    # corrupted magic
    blob = bytearray(path.read_bytes())
    blob[:4] = b"XXXX"
    path.write_bytes(bytes(blob))
    assert HashedFtrlModel().load(path) is False

    # truncated record section
    _trained_model().save(path)
    path.write_bytes(path.read_bytes()[:-4])
    assert HashedFtrlModel().load(path) is False

    # missing file
    assert HashedFtrlModel().load(tmp_path / "absent.waft") is False


def test_waft_header_carries_hash_dim_and_feature_count(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft"
    model = _trained_model()
    model.save(path)

    header = struct.Struct("<4sHIffffQI")
    magic, version, hash_dim, _alpha, _beta, _l1, _l2, update_count, feature_count = header.unpack_from(
        path.read_bytes()
    )
    assert magic == b"WAFT"
    assert version == 1
    assert hash_dim == HASH_DIM
    assert update_count == 10
    assert feature_count == 3
    assert path.stat().st_size == header.size + feature_count * struct.calcsize("<Iff")


def test_waft_save_is_atomic_leaving_no_tmp_file(tmp_path) -> None:
    path = tmp_path / "nested" / "frontier-model.waft"
    _trained_model().save(path)

    assert path.exists()
    assert list(path.parent.glob("*.tmp")) == []
    # a second save replaces the file in place
    _trained_model().save(path)
    assert HashedFtrlModel().load(path) is True


def test_save_model_skips_untrained_model(tmp_path, monkeypatch) -> None:
    path = tmp_path / "frontier-model.waft"
    monkeypatch.setattr(
        online_model,
        "_settings",
        lambda: type("S", (), {"frontier_model_path": str(path), "frontier_model_save_every_updates": 200})(),
    )
    monkeypatch.setattr(online_model, "MODEL", HashedFtrlModel())

    online_model.save_model()
    assert not path.exists()

    online_model.MODEL.update((3,), 1.0)
    online_model.save_model()
    assert path.exists()


def test_update_expected_reward_saves_on_cadence_and_trains_in_place(tmp_path, monkeypatch) -> None:
    path = tmp_path / "frontier-model.waft"
    monkeypatch.setattr(
        online_model,
        "_settings",
        lambda: type("S", (), {"frontier_model_path": str(path), "frontier_model_save_every_updates": 3})(),
    )
    monkeypatch.setattr(online_model, "MODEL", HashedFtrlModel())
    monkeypatch.setattr(online_model, "_loaded", True)

    online_model.update_expected_reward((5,), 1.0)
    online_model.update_expected_reward((5,), 1.0)
    assert not path.exists()
    online_model.update_expected_reward((5,), 1.0)
    assert path.exists()

    restored = HashedFtrlModel()
    assert restored.load(path) is True
    assert restored.update_count == 3
    assert online_model.predict_expected_reward((5,)) > 0.5


def test_module_model_is_a_single_shared_instance() -> None:
    # frontier loop is the single writer; everything imports this one object
    assert online_model.MODEL is MODEL
