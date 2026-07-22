from __future__ import annotations

import struct
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from webarchiver.ai import online_model
from webarchiver.ai.online_model import FEATURE_SCHEMA_VERSION, MODEL, HashedFtrlModel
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
    assert restored.correct_count == original.correct_count
    assert restored.absolute_error_sum == pytest.approx(original.absolute_error_sum, rel=1e-9)
    assert restored.feature_observations == original.feature_observations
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

    header = struct.Struct("<4sHHIffffQIQd")
    (
        magic,
        version,
        feature_schema,
        hash_dim,
        _alpha,
        _beta,
        _l1,
        _l2,
        update_count,
        feature_count,
        correct_count,
        _absolute_error_sum,
    ) = header.unpack_from(path.read_bytes())
    assert magic == b"WAFT"
    assert version == 3
    assert feature_schema == FEATURE_SCHEMA_VERSION
    assert hash_dim == HASH_DIM
    assert update_count == 10
    assert feature_count == 3
    assert correct_count == model.correct_count
    assert path.stat().st_size == header.size + feature_count * struct.calcsize("<IffQ")


def test_waft_load_rejects_legacy_feature_schema(tmp_path) -> None:
    path = tmp_path / "legacy-frontier-model.waft"
    legacy_header = struct.Struct("<4sHIffffQI")
    path.write_bytes(legacy_header.pack(b"WAFT", 1, HASH_DIM, 0.05, 1.0, 0.0, 1.0, 0, 0))

    assert HashedFtrlModel().load(path) is False


def test_confidence_is_zero_until_training_and_uses_feature_evidence() -> None:
    model = HashedFtrlModel()
    cold = model.predict_with_confidence((17, 29))
    assert cold.expected_reward == pytest.approx(0.5)
    assert cold.confidence == 0.0
    assert cold.evidence_count == 0
    assert cold.feature_coverage == 0.0
    assert cold.estimated_accuracy == 0.0

    for _ in range(40):
        model.update((17, 29), 1.0)

    warm = model.predict_with_confidence((17, 29))
    assert warm.confidence > 0.0
    assert warm.estimated_accuracy > 0.9
    assert warm.evidence_count == 40
    assert warm.feature_coverage == 1.0
    assert model.predict_with_confidence((999_999,)).confidence == 0.0


def test_confidence_stays_low_when_most_current_features_are_unseen() -> None:
    model = HashedFtrlModel()
    for _ in range(100):
        model.update((1,), 1.0)

    prediction = model.predict_with_confidence((1, *range(2, 102)))

    assert prediction.feature_coverage == pytest.approx(1 / 101)
    assert prediction.evidence_count == 0
    assert prediction.confidence < 0.001
    assert prediction.estimated_accuracy < 0.001


def test_invalid_reward_and_feature_indices_are_rejected() -> None:
    model = HashedFtrlModel()

    for invalid_reward in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="reward must be finite"):
            model.update((1,), invalid_reward)
    with pytest.raises(ValueError, match="feature index"):
        model.predict((-1,))
    with pytest.raises(ValueError, match="feature index"):
        model.update((HASH_DIM,), 1.0)
    with pytest.raises(TypeError, match="feature indices must be integers"):
        model.predict((True,))
    with pytest.raises(TypeError, match="feature indices must be integers"):
        model.update((1.5,), 1.0)

    assert model.update_count == 0


def test_failed_load_clears_existing_learned_state(tmp_path) -> None:
    model = _trained_model()

    assert model.update_count > 0
    assert model.load(tmp_path / "absent.waft") is False
    assert model.z == {}
    assert model.n == {}
    assert model.feature_observations == {}
    assert model.update_count == 0
    assert model.correct_count == 0
    assert model.absolute_error_sum == 0.0
    assert model.predict_with_confidence((17,)).confidence == 0.0


def test_waft_save_is_atomic_leaving_no_tmp_file(tmp_path) -> None:
    path = tmp_path / "nested" / "frontier-model.waft"
    _trained_model().save(path)

    assert path.exists()
    assert list(path.parent.glob("*.tmp")) == []
    # a second save replaces the file in place
    _trained_model().save(path)
    assert HashedFtrlModel().load(path) is True


def test_concurrent_saves_leave_one_valid_model_file(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft"
    model = _trained_model()

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda _index: model.save(path), range(32)))

    restored = HashedFtrlModel()
    assert restored.load(path) is True
    assert restored.update_count == model.update_count
    assert list(tmp_path.glob("*.tmp")) == []


def test_concurrent_model_instances_use_distinct_temporary_files(tmp_path, monkeypatch) -> None:
    path = tmp_path / "frontier-model.waft"
    models = (_trained_model(), _trained_model(alpha=0.1))
    barrier = Barrier(len(models))
    temporary_paths: list[str] = []
    real_mkstemp = online_model.tempfile.mkstemp

    def coordinated_mkstemp(*args, **kwargs):
        descriptor, tmp_name = real_mkstemp(*args, **kwargs)
        temporary_paths.append(tmp_name)
        barrier.wait()
        return descriptor, tmp_name

    monkeypatch.setattr(online_model.tempfile, "mkstemp", coordinated_mkstemp)
    with ThreadPoolExecutor(max_workers=len(models)) as executor:
        futures = [executor.submit(model.save, path) for model in models]
        for future in futures:
            future.result()

    assert len(set(temporary_paths)) == len(models)
    assert list(path.parent.glob("*.tmp")) == []
    assert any(model.load(path) for model in models)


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


def test_concurrent_updates_do_not_skip_save_cadence(tmp_path, monkeypatch) -> None:
    path = tmp_path / "frontier-model.waft"
    barrier = Barrier(3)

    class CoordinatedModel(HashedFtrlModel):
        def _update_with_count(self, x, reward):
            result = super()._update_with_count(x, reward)
            barrier.wait()
            return result

    model = CoordinatedModel()
    monkeypatch.setattr(
        online_model,
        "_settings",
        lambda: type(
            "S",
            (),
            {
                "frontier_model_path": str(path),
                "frontier_model_save_every_updates": 2,
            },
        )(),
    )
    monkeypatch.setattr(online_model, "MODEL", model)
    monkeypatch.setattr(online_model, "_loaded", True)

    with ThreadPoolExecutor(max_workers=3) as executor:
        futures = [executor.submit(online_model.update_expected_reward, (5,), 1.0) for _ in range(3)]
        for future in futures:
            future.result()

    restored = HashedFtrlModel()
    assert restored.load(path) is True
    assert restored.update_count == 3


def test_module_model_is_a_single_shared_instance() -> None:
    # frontier loop is the single writer; everything imports this one object
    assert online_model.MODEL is MODEL
