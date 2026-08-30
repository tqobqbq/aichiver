from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from aichiver.application.learning.status import DurableLearningStatusService
from aichiver.db.models import SweepState
from aichiver.learning.model.checkpoint import (
    FamilyCheckpointStore,
    FamilyCheckpointManifest,
    FamilyCheckpointUnavailable,
)
from aichiver.learning.model.families import (
    CALIBRATION_CONTRACT,
    MODEL_FAMILY_NAMES,
    ModelFamilies,
    ModelFamilyName,
    feature_schema_for_family,
)
from aichiver.learning.model.ftrl import (
    FTRL_STATE_FORMAT_VERSION,
    HashedFtrlModel,
)


def test_status_contains_only_committed_checkpoint_and_sweep_facts() -> None:
    sweep = SweepState(
        id=1,
        cursor=25,
        fixed_tail=100,
        threshold_round=750_000,
        urgency_policy_version="policy-digest",
        sweep_started_at=datetime(2026, 8, 23, tzinfo=UTC),
    )

    result = DurableLearningStatusService().snapshot(
        _Db(sweep),
        checkpoints=_Checkpoints(),
    )

    assert result["profile"] == "aichiver-durable-learning-status-v1"
    assert result["policy"]["mode"] in {
        "disabled",
        "shadow",
        "training",
        "admission",
        "active",
        "expansion_active",
    }
    assert result["sweep"] == {
        "cursor": 25,
        "fixed_tail": 100,
        "threshold_round": 750_000,
        "urgency_policy_version": "policy-digest",
        "sweep_started_at": 1_787_443_200,
        "completion": 0.25,
    }
    families = result["checkpoints"]["families"]
    assert [item["family"] for item in families] == [
        name.value for name in MODEL_FAMILY_NAMES
    ]
    assert all(item["state"] == "committed" for item in families)
    assert result["feedback"] == {
        "durable_counts_available": False,
        "exact_expansion_count": None,
        "lower_bound_telemetry_count": None,
        "weak_expansion_count": None,
        "reason": "feedback counters are not part of a committed checkpoint",
    }
    wire = str(result).casefold()
    assert "rpc" not in wire
    assert "fast_lane" not in wire
    assert "uncheckpointed" not in wire


def test_status_distinguishes_missing_and_invalid_manifests() -> None:
    result = DurableLearningStatusService().snapshot(
        _Db(None),
        checkpoints=_BrokenCheckpoints(),
    )

    assert result["sweep"] is None
    assert [
        item["state"] for item in result["checkpoints"]["families"]
    ] == ["missing", "invalid", "missing"]


def test_status_reports_an_invalidated_family_as_unavailable() -> None:
    result = DurableLearningStatusService().snapshot(
        _Db(None),
        checkpoints=_UnavailableCheckpoint(),
    )

    assert result["checkpoints"]["families"][0] == {
        "family": ModelFamilyName.PAGE_DIRECT.value,
        "state": "unavailable",
        "reason": "checkpoint-invalidated",
    }


@pytest.mark.parametrize(
    "damage",
    ("missing-member", "member-digest-mismatch", "corrupt-calibration"),
)
def test_status_rejects_every_incomplete_generation_without_hiding_others(
    tmp_path: Path,
    damage: str,
) -> None:
    store = FamilyCheckpointStore(tmp_path / "learning.waft")
    families = ModelFamilies.fresh()
    for family in families.all():
        family.update((1, 2), 1.0)
    store.save_all(families)
    _damage_generation(store, damage=damage)

    result = DurableLearningStatusService().snapshot(
        _Db(None),
        checkpoints=store,
    )

    assert [
        item["state"] for item in result["checkpoints"]["families"]
    ] == ["invalid", "committed", "committed"]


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


class _Db:
    def __init__(self, sweep: SweepState | None) -> None:
        self._sweep = sweep

    def get(self, model: object, key: int) -> SweepState | None:
        assert model is SweepState
        assert key == 1
        return self._sweep


class _Checkpoints:
    def read_manifest(
        self,
        name: ModelFamilyName,
    ) -> FamilyCheckpointManifest:
        schema = feature_schema_for_family(name)
        return FamilyCheckpointManifest(
            family=name,
            generation=2,
            lineage=ModelFamilies.fresh(member_count=1).get(name).lineage,
            feature_schema_contract=schema.contract,
            feature_schema_version=schema.version,
            feature_schema_digest=schema.digest,
            ftrl_state_format_version=FTRL_STATE_FORMAT_VERSION,
            calibration_contract=CALIBRATION_CONTRACT,
            bootstrap_seed="seed",
            sample_count=10,
            member_update_counts=(8, 6, 7),
            family_model_digest="a" * 64,
            calibration_digest="b" * 64,
            path=Path(f"{name.value}.manifest.json"),
        )


class _BrokenCheckpoints:
    def read_manifest(
        self,
        name: ModelFamilyName,
    ) -> FamilyCheckpointManifest | None:
        if name is MODEL_FAMILY_NAMES[1]:
            raise ValueError("corrupt")
        return None


class _UnavailableCheckpoint:
    def read_manifest(
        self,
        name: ModelFamilyName,
    ) -> FamilyCheckpointUnavailable | None:
        if name is not ModelFamilyName.PAGE_DIRECT:
            return None
        return FamilyCheckpointUnavailable(
            family=name,
            path=Path("page-direct.manifest.json"),
        )
