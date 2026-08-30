from __future__ import annotations

import json
import struct
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

import aichiver.learning.model.ftrl as online_model
from aichiver.learning.model.calibration import CalibrationTelemetry
from aichiver.learning.model.ftrl import (
    FTRL_STATE_FORMAT_VERSION,
    HashedFtrlModel,
)
from aichiver.learning.model.schemas import (
    HTML_LINK_EXTRACTOR_SCHEMA,
    PAGE_EXTRACTOR_SCHEMA,
    ExtractorFeatureSchema,
)
from aichiver.learning.discovery.features import (
    FEATURE_NAMESPACE_SIZE,
    HASH_DIM,
    FeatureNamespace,
)


def _model(
    *,
    feature_schema: ExtractorFeatureSchema = HTML_LINK_EXTRACTOR_SCHEMA,
    **state: object,
) -> HashedFtrlModel:
    return HashedFtrlModel(feature_schema=feature_schema, **state)


def _trained_model(
    *,
    feature_schema: ExtractorFeatureSchema = HTML_LINK_EXTRACTOR_SCHEMA,
    **hyperparams: float,
) -> HashedFtrlModel:
    model = HashedFtrlModel(
        feature_schema=feature_schema,
        **hyperparams,
    )
    for _ in range(5):
        model.update((17, 29), 1.0)
        model.update((41,), 0.0)
    return model


def test_waft_file_roundtrip_restores_predictions_and_update_count(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft"
    original = _trained_model()
    original.save(path)

    restored = _model()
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


def test_waft_state_cannot_cross_page_and_link_schemas(tmp_path) -> None:
    link_path = tmp_path / "link.waft"
    page_path = tmp_path / "page.waft"
    _trained_model().save(link_path)
    _trained_model(feature_schema=PAGE_EXTRACTOR_SCHEMA).save(page_path)

    assert _model(feature_schema=PAGE_EXTRACTOR_SCHEMA).load(link_path) is False
    assert _model().load(page_path) is False


@pytest.mark.parametrize(
    "changed_schema",
    (
        replace(HTML_LINK_EXTRACTOR_SCHEMA, contract="html-link-features-next"),
        replace(
            HTML_LINK_EXTRACTOR_SCHEMA,
            version=HTML_LINK_EXTRACTOR_SCHEMA.version + 1,
        ),
        replace(HTML_LINK_EXTRACTOR_SCHEMA, extractor_digest="0" * 64),
    ),
)
def test_waft_state_rejects_any_extractor_contract_change(
    tmp_path,
    changed_schema: ExtractorFeatureSchema,
) -> None:
    path = tmp_path / "link.waft"
    _trained_model().save(path)

    assert _model(feature_schema=changed_schema).load(path) is False


def test_waft_load_rejects_mismatched_header_and_starts_fresh(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft"
    _trained_model().save(path)

    # hyperparameter mismatch: the persisted weights are meaningless -> refuse
    assert _model(alpha=0.5).load(path) is False

    # corrupted magic
    blob = bytearray(path.read_bytes())
    blob[:4] = b"XXXX"
    path.write_bytes(bytes(blob))
    assert _model().load(path) is False

    # truncated record section
    _trained_model().save(path)
    path.write_bytes(path.read_bytes()[:-4])
    assert _model().load(path) is False

    # missing file
    assert _model().load(tmp_path / "absent.waft") is False


def test_waft_header_carries_hash_dim_and_feature_count(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft"
    model = _trained_model()
    model.save(path)

    header = struct.Struct("<4sHHHI32sffffQIQd")
    (
        magic,
        version,
        schema_storage_code,
        schema_version,
        hash_dim,
        schema_digest,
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
    assert version == FTRL_STATE_FORMAT_VERSION
    assert schema_storage_code == HTML_LINK_EXTRACTOR_SCHEMA.storage_code
    assert schema_version == HTML_LINK_EXTRACTOR_SCHEMA.version
    assert schema_digest == bytes.fromhex(HTML_LINK_EXTRACTOR_SCHEMA.digest)
    assert hash_dim == HASH_DIM
    assert update_count == 10
    assert feature_count == 3
    assert correct_count == model.correct_count
    assert path.stat().st_size == header.size + feature_count * struct.calcsize("<IffQ")


def test_waft_load_rejects_legacy_feature_schema(tmp_path) -> None:
    path = tmp_path / "legacy-frontier-model.waft"
    legacy_header = struct.Struct("<4sHIffffQI")
    path.write_bytes(legacy_header.pack(b"WAFT", 1, HASH_DIM, 0.05, 1.0, 0.0, 1.0, 0, 0))

    assert _model().load(path) is False


def test_confidence_is_zero_until_training_and_uses_feature_evidence() -> None:
    model = _model()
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
    model = _model()
    for _ in range(100):
        model.update((1,), 1.0)

    prediction = model.predict_with_confidence((1, *range(2, 102)))

    assert prediction.feature_coverage == pytest.approx(1 / 101)
    assert prediction.evidence_count == 0
    assert prediction.confidence < 0.001
    assert prediction.estimated_accuracy < 0.001


def test_primary_channel_familiarity_cannot_hide_an_unseen_anchor() -> None:
    model = _model()
    structure = tuple(int(FeatureNamespace.STRUCTURE) * FEATURE_NAMESPACE_SIZE + offset for offset in (11, 12))
    anchor = tuple(int(FeatureNamespace.ANCHOR) * FEATURE_NAMESPACE_SIZE + offset for offset in (21, 22))
    for _ in range(20):
        model.update(structure, 1.0)

    prediction = model.predict_with_confidence((*structure, *anchor))

    assert prediction.channel_coverage == (("structure", 1.0), ("anchor", 0.0))
    assert prediction.feature_coverage == 0.0
    assert prediction.confidence == 0.0
    assert prediction.estimated_accuracy == 0.0


def test_channel_support_is_not_weighted_by_feature_count() -> None:
    model = _model(update_count=40, correct_count=40)
    structure_many = tuple(
        int(FeatureNamespace.STRUCTURE) * FEATURE_NAMESPACE_SIZE + offset
        for offset in range(101, 201)
    )
    anchor_many = tuple(
        int(FeatureNamespace.ANCHOR) * FEATURE_NAMESPACE_SIZE + offset
        for offset in range(301, 401)
    )
    vector_with_many_structure = (*structure_many, anchor_many[0])
    vector_with_many_anchor = (structure_many[0], *anchor_many)
    model.feature_observations = {index: 8 for index in (*structure_many, *anchor_many)}

    first = model.predict_with_confidence(vector_with_many_structure)
    second = model.predict_with_confidence(vector_with_many_anchor)

    assert first.feature_coverage == pytest.approx(second.feature_coverage)
    assert first.confidence == pytest.approx(second.confidence)


@pytest.mark.parametrize(
    "derived_namespace",
    (FeatureNamespace.LEXICON, FeatureNamespace.INTERACTION),
)
def test_derived_namespaces_do_not_create_confidence(
    derived_namespace: FeatureNamespace,
) -> None:
    model = _model()
    derived = int(derived_namespace) * FEATURE_NAMESPACE_SIZE + 1
    unseen_structure = int(FeatureNamespace.STRUCTURE) * FEATURE_NAMESPACE_SIZE + 2
    for _ in range(20):
        model.update((derived,), 1.0)

    prediction = model.predict_with_confidence((unseen_structure, derived))

    assert prediction.channel_coverage == (("structure", 0.0),)
    assert prediction.confidence == 0.0
    assert prediction.estimated_accuracy == 0.0


def test_same_index_is_decoded_by_the_bound_extractor_schema() -> None:
    shared_index = int(FeatureNamespace.LEXICON) * FEATURE_NAMESPACE_SIZE + 7
    page = _model(feature_schema=PAGE_EXTRACTOR_SCHEMA)
    link = _model()
    for _ in range(20):
        page.update((shared_index,), 1.0)
        link.update((shared_index,), 1.0)

    page_prediction = page.predict_with_confidence((shared_index,))
    link_prediction = link.predict_with_confidence((shared_index,))

    assert PAGE_EXTRACTOR_SCHEMA.support_channel_name(shared_index) == "dom_text"
    assert HTML_LINK_EXTRACTOR_SCHEMA.support_channel_name(shared_index) is None
    assert page_prediction.channel_coverage == (("dom_text", 1.0),)
    assert page_prediction.confidence > 0.0
    assert link_prediction.channel_coverage == ()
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


def test_calibration_sidecar_roundtrip_and_schema_mismatch(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft.calibration.json"
    original = CalibrationTelemetry()
    original.observe_update(
        expected_reward=0.8,
        confidence=0.5,
        reward=1.0,
        model_update_count=1,
    )
    original.save(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    )

    restored = CalibrationTelemetry()
    assert restored.load(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    ) is True
    assert restored.report() == original.report()

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["feature_schema_contract"] == (
        HTML_LINK_EXTRACTOR_SCHEMA.contract
    )
    assert payload["feature_schema_digest"] == HTML_LINK_EXTRACTOR_SCHEMA.digest
    assert restored.load(
        path,
        feature_schema=PAGE_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    ) is False

    assert restored.load(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="b" * 64,
    ) is False
    assert restored.report()["total_updates"] == 0

    assert restored.load(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    ) is True

    assert restored.load(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=2,
        model_digest="a" * 64,
    ) is False
    assert restored.report()["reward_paired_updates"] == 0


def test_calibration_sidecar_rejects_corrupt_bin_totals(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft.calibration.json"
    telemetry = CalibrationTelemetry()
    telemetry.observe_update(
        expected_reward=0.8,
        confidence=0.5,
        reward=1.0,
        model_update_count=1,
    )
    telemetry.save(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["reward"]["bins"][0]["count"] = 1
    path.write_text(json.dumps(payload), encoding="utf-8")

    restored = CalibrationTelemetry()
    assert restored.load(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    ) is False
    assert restored.report()["total_updates"] == 0


def test_calibration_sidecar_rejects_recursively_nested_json(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft.calibration.json"
    path.write_text("[" * 2_000 + "0" + "]" * 2_000, encoding="ascii")
    restored = CalibrationTelemetry()

    assert restored.load(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    ) is False
    assert restored.report()["total_updates"] == 0


def test_calibration_sidecar_rejects_more_updates_than_the_model(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft.calibration.json"
    telemetry = CalibrationTelemetry()
    for _ in range(2):
        telemetry.observe_update(
            expected_reward=0.8,
            confidence=0.5,
            reward=1.0,
            model_update_count=1,
        )
    telemetry.save(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    )

    restored = CalibrationTelemetry()
    assert restored.load(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    ) is False
    assert restored.report()["total_updates"] == 0


def test_calibration_sidecar_rejects_direction_without_reward_pair(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft.calibration.json"
    empty_path = tmp_path / "empty.calibration.json"
    telemetry = CalibrationTelemetry()
    telemetry.observe_update(
        expected_reward=0.8,
        confidence=0.5,
        reward=1.0,
        model_update_count=1,
    )
    telemetry.save(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    )
    CalibrationTelemetry().save(
        empty_path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    empty_payload = json.loads(empty_path.read_text(encoding="utf-8"))
    payload["reward_unpaired_updates"] = 1
    payload["reward"] = empty_payload["reward"]
    path.write_text(json.dumps(payload), encoding="utf-8")

    restored = CalibrationTelemetry()
    assert restored.load(
        path,
        feature_schema=HTML_LINK_EXTRACTOR_SCHEMA,
        model_update_count=1,
        model_digest="a" * 64,
    ) is False
    assert restored.report()["total_updates"] == 0


def test_invalid_reward_and_feature_indices_are_rejected() -> None:
    model = _model()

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
    assert _model().load(path) is True


def test_concurrent_saves_leave_one_valid_model_file(tmp_path) -> None:
    path = tmp_path / "frontier-model.waft"
    model = _trained_model()

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda _index: model.save(path), range(32)))

    restored = _model()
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
