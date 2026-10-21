from __future__ import annotations

from datetime import UTC, datetime
from dataclasses import replace
from pathlib import Path

import pytest
from tests.helpers.learning_features import link_features, page_features

from aichiver.crawl.frontier.state import SWEEP_START_CURSOR
from aichiver.crawl.learning.runtime import CoordinatorLearningRuntime
from aichiver.crawl.learning.status import DurableLearningStatusService
from aichiver.db.models import SweepState
from aichiver.learning.discovery.policy import LearningMode, PolicyError, load_topic_learning_policy
from aichiver.learning.model.checkpoint import FamilyCheckpointStore
from aichiver.learning.model.families import (
    CALIBRATION_CONTRACT,
    MODEL_FAMILY_NAMES,
    ModelFamilies,
    ModelFamilyName,
)


_POLICY_STATE = '{"profile":"policy-test-v1"}'


def _learning(*, failure: PolicyError | None = None) -> CoordinatorLearningRuntime:
    return CoordinatorLearningRuntime(
        policy=None if failure else replace(load_topic_learning_policy(), mode=LearningMode.DISABLED),
        checkpoint_store=None,
        families=None,
        checkpoint_every_updates=1,
        policy_failure=failure,
    )


def test_status_separates_live_state_from_committed_checkpoint_and_sweep_facts(
    tmp_path: Path,
) -> None:
    sweep = SweepState(
        id=1,
        cursor=25,
        fixed_tail=100,
        threshold_round=750_000,
        urgency_policy_state=_POLICY_STATE,
        sweep_started_at=datetime(2026, 8, 23, tzinfo=UTC),
    )
    store = FamilyCheckpointStore(tmp_path)
    families = ModelFamilies.fresh()
    for family in families.all():
        features = page_features(1, 2) if family is families.page_direct else link_features(1, 2)
        family.update(features, (1.0, 0.0, 0.0) if family.ensemble.class_count == 3 else 1.0)
        store.save_family(family)

    result = DurableLearningStatusService().snapshot(
        _Db(sweep), checkpoints=store, learning=_learning(),
    )

    assert result["policy"] == {
        "available": True,
        "version": "topic-learning-policy-v2",
        "mode": "disabled",
        "predict": False,
        "update": False,
        "admission": False,
        "ordinary_gate": False,
        "expansion_in_value": False,
    }
    assert result["sweep"] == {
        "cursor": 25,
        "fixed_tail": 100,
        "threshold_round": 750_000,
        "urgency_policy_state": _POLICY_STATE,
        "sweep_started_at": 1_787_443_200,
        "completion": 0.25,
    }
    rows = result["checkpoints"]["families"]
    page = families.page_direct
    assert rows[0] == {
        "family": "page_direct",
        "state": "committed",
        "lineage": page.lineage,
        "feature_schema_contract": page.ensemble.feature_schema.contract,
        "feature_schema_version": page.ensemble.feature_schema.version,
        "calibration_contract": CALIBRATION_CONTRACT,
        "bootstrap_phase": page.ensemble.bootstrap_phase,
        "sample_count": 1,
        "member_update_counts": list(page.ensemble.member_update_counts),
        "independent_updates": 1,
        "soft_updates": 0,
        "class_count": 3,
        "feature_count": page.ensemble.feature_count,
        "feature_bytes": page.ensemble.feature_bytes,
        "max_features": page.ensemble.max_features,
        "max_feature_bytes": page.ensemble.max_feature_bytes,
        "bytes_kind": "encoded-parameter-accounting",
    }
    assert [row["family"] for row in rows] == [
        name.value for name in MODEL_FAMILY_NAMES
    ]
    assert all(row["state"] == "committed" for row in rows)
    wire = str(result).casefold()
    assert "rpc" not in wire
    assert "fast_lane" not in wire
    assert "uncheckpointed" not in wire


@pytest.mark.parametrize(
    ("cursor", "fixed_tail", "lowest_url_id", "completion"),
    [
        (SWEEP_START_CURSOR, 100, 1, 0.0),
        (SWEEP_START_CURSOR, SWEEP_START_CURSOR, None, 1.0),
        (100, 100, 1, 1.0),
        (-6, 3, -10, 0.357143),
        (0, 0, -3, 1.0),
        (-3, 0, -3, 0.25),
    ],
)
def test_sweep_completion_measures_the_span_from_the_lowest_url_id(
    tmp_path: Path,
    cursor: int,
    fixed_tail: int,
    lowest_url_id: int | None,
    completion: float,
) -> None:
    sweep = SweepState(
        id=1,
        cursor=cursor,
        fixed_tail=fixed_tail,
        threshold_round=0,
        urgency_policy_state=_POLICY_STATE,
        sweep_started_at=datetime(2026, 8, 23, tzinfo=UTC),
    )

    result = DurableLearningStatusService().snapshot(
        _Db(sweep, lowest_url_id=lowest_url_id),
        checkpoints=FamilyCheckpointStore(tmp_path),
        learning=_learning(),
    )

    assert result["sweep"]["completion"] == completion


def test_status_distinguishes_missing_and_invalid_checkpoints(tmp_path: Path) -> None:
    store = FamilyCheckpointStore(tmp_path)
    store.path(ModelFamilyName.HTML_LINK_DIRECT).write_bytes(b"not json\n")

    result = DurableLearningStatusService().snapshot(
        _Db(None), checkpoints=store, learning=_learning(),
    )

    assert result["sweep"] is None
    assert result["checkpoints"]["families"] == [
        {"family": "page_direct", "state": "missing"},
        {
            "family": "html_link_direct",
            "state": "invalid",
            "error_kind": "JSONDecodeError",
        },
        {"family": "html_link_one_hop_expansion", "state": "missing"},
        {"family": "html_link_discovery", "state": "missing"},
    ]


def test_status_reports_the_policy_failure_the_coordinator_started_with(
    tmp_path: Path,
) -> None:
    result = DurableLearningStatusService().snapshot(
        _Db(None),
        checkpoints=FamilyCheckpointStore(tmp_path),
        learning=_learning(failure=PolicyError("mode: invalid")),
    )

    assert result["policy"] == {
        "available": False,
        "mode": "disabled",
        "error_kind": "PolicyError",
    }


def test_status_distinguishes_soft_updates_from_independent_probability_calibration(tmp_path) -> None:
    store = FamilyCheckpointStore(tmp_path)
    families = ModelFamilies.fresh()
    direct = families.html_link_direct
    features = link_features(3, 7)
    served = direct.predict(features)
    direct.update(features, (0.0, 1.0, 0.0), served_prediction=served)
    store.save_family(direct)
    direct.update(features, (0.3, 0.5, 0.2), served_prediction=direct.predict(features), independent_label=False)
    runtime = CoordinatorLearningRuntime(
        policy=replace(load_topic_learning_policy(), mode=LearningMode.TRAINING),
        checkpoint_store=store, families=families, checkpoint_every_updates=100,
    )
    result = DurableLearningStatusService().snapshot(_Db(None), checkpoints=store, learning=runtime)
    committed = result["checkpoints"]["families"][1]
    current = result["runtime"]["families"][1]
    assert (committed["sample_count"], committed["independent_updates"], committed["soft_updates"]) == (1, 1, 0)
    assert (current["sample_count"], current["independent_updates"], current["soft_updates"]) == (2, 1, 1)
    assert current["feature_count"] <= current["max_features"]
    assert current["feature_bytes"] <= current["max_feature_bytes"]
    assert current["calibration"]["independent_only"] is True
    assert current["calibration"]["classes"]["count"] == 1
    means = current["calibration"]["classes"]["per_class"]
    assert means["weak"]["outcome_mean"] == 1.0
    assert tuple(means[label]["prediction_mean"] for label in ("strong", "weak", "irrelevant")) == pytest.approx(served.class_probabilities)
    runtime.close()


class _Db:
    def __init__(self, sweep: SweepState | None, *, lowest_url_id: int | None = 1) -> None:
        self._sweep = sweep
        self._lowest_url_id = lowest_url_id

    def scalar(self, statement: object) -> int | None:
        assert "min(get_urls.id)" in str(statement)
        return self._lowest_url_id

    def get(self, model: object, key: int) -> SweepState | None:
        assert model is SweepState
        assert key == 1
        return self._sweep
